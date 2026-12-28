"""Google Contacts CSV importer.

Handles both header sets Google has shipped:

- the legacy "Google CSV" (`Given Name`, `E-mail 1 - Type`, `Group Membership`, …)
- the current export (`First Name`, `E-mail 1 - Label`, `Labels`, `Organization Name`, …)

Every numbered slot is read (not just 1–3). A cell can hold several values joined with ` ::: `,
and a label starting with `* ` marks the primary value. Each row is one source record, keyed by
a hash of its content: Google's CSV carries no stable id, so an edited row arrives as a new record
and identifier matching queues it as a possible duplicate. Every column is kept as a raw field.
"""

from __future__ import annotations

import csv
import hashlib
import io
import json
import re
from collections import defaultdict
from datetime import UTC, datetime
from itertools import zip_longest

from app.schemas.contact import (
    Address,
    Event,
    LabeledValue,
    Note,
    Photo,
    RawField,
    Relationship,
    ServiceHandle,
    SourceRecord,
)
from app.schemas.imports import ImportItem, ImportReport
from app.services.ingest import FragmentBuilder, IngestService, ParsedRecord
from app.services.profile_fields import is_deceased_label, normalize_gender, read_key_value

SOURCE = "google"
MULTI_SEPARATOR = ":::"
_SLOT = re.compile(r"^(?P<kind>E-mail|Phone|Address|Relation|Website|IM|Event|Custom Field|Organization) (?P<n>\d+) - (?P<part>.+)$")
# Google's built-in contact groups appear as `* name`. `myContacts` is on every contact and carries
# no information, so it is not turned into a tag (the raw column keeps it).
_SYSTEM_LABELS = {"starred": "Starred", "friends": "Friends", "family": "Family", "coworkers": "Coworkers"}
_SKIPPED_SYSTEM_LABELS = {"mycontacts"}
_ADDRESS_PARTS = {"PO Box": "po_box", "Extended Address": "extended", "Street": "street", "City": "city", "Region": "region", "Postal Code": "postal_code", "Country": "country"}

# canonical path -> header candidates (legacy first, then current)
_SCALARS = {
    "name.first": ("Given Name", "First Name"),
    "name.middle": ("Additional Name", "Middle Name"),
    "name.last": ("Family Name", "Last Name"),
    "name.prefix": ("Name Prefix",),
    "name.suffix": ("Name Suffix",),
    "name.phonetic_first": ("Given Name Yomi", "Phonetic First Name"),
    "name.phonetic_middle": ("Additional Name Yomi", "Phonetic Middle Name"),
    "name.phonetic_last": ("Family Name Yomi", "Phonetic Last Name"),
    "nickname": ("Nickname",),
    "organization.company": ("Organization 1 - Name", "Organization Name"),
    "organization.title": ("Organization 1 - Title", "Organization Title"),
    "organization.department": ("Organization 1 - Department", "Organization Department"),
}


class GoogleCSVImporter:
    def __init__(self, ingest: IngestService) -> None:
        self.ingest = ingest

    def import_text(self, csv_payload: str, *, label: str | None = None) -> ImportReport:
        report = ImportReport(label=label)
        reader = csv.DictReader(io.StringIO(csv_payload.lstrip("﻿")))
        for index, row in enumerate(reader):
            try:
                parsed = self.parse_row(row, index=index, label=label)
            except Exception as exc:
                report.add(ImportItem(index=index, action="failed", display_name=row.get("Name"), error=f"{type(exc).__name__}: {exc}"))
                continue
            report.add(self.ingest.ingest(parsed, index=index))
        return report.finish()

    def parse_row(self, row: dict[str, str | None], *, index: int, label: str | None) -> ParsedRecord:
        row = {key.strip(): (value or "").strip() for key, value in row.items() if key is not None and isinstance(value, str | None)}
        raw_payload = json.dumps(row, ensure_ascii=False)
        record_id = "row-sha256:" + hashlib.sha256(raw_payload.encode()).hexdigest()[:32]
        now = datetime.now(UTC)
        b = FragmentBuilder(SOURCE, record_id, now)
        contact = b.contact

        def column(*names: str) -> tuple[str | None, str | None]:
            for name in names:
                if row.get(name):
                    return row[name], name
            return None, None

        for key, value in row.items():
            if value:
                contact.raw_fields.append(RawField(name=key.upper().replace(" ", "_"), value=value, line=f"{key}={value}", source=SOURCE, source_record_id=record_id))

        for path, headers in _SCALARS.items():
            value, header = column(*headers)
            if header:
                b.set(path, value, header)

        slots = _slots(row)
        for n, parts in sorted(slots["E-mail"].items()):
            for value, lbl, primary in _values(parts):
                contact.emails.append(LabeledValue(value=value, label=lbl, type="email", is_primary=primary, provenance=b.prov(f"E-mail {n} - Value", _label_header("E-mail", n, parts))))
        for n, parts in sorted(slots["Phone"].items()):
            for value, lbl, primary in _values(parts):
                contact.phones.append(LabeledValue(value=value, label=lbl, type="tel", is_primary=primary, provenance=b.prov(f"Phone {n} - Value", _label_header("Phone", n, parts))))
        for n, parts in sorted(slots["Website"].items()):
            for value, lbl, primary in _values(parts):
                contact.urls.append(LabeledValue(value=value, label=lbl, type="url", is_primary=primary, provenance=b.prov(f"Website {n} - Value", _label_header("Website", n, parts))))
        if row.get("Profile URL") and row["Profile URL"] not in {u.value for u in contact.urls}:
            contact.urls.append(LabeledValue(value=row["Profile URL"], label="profile", type="url", provenance=b.prov("Profile URL")))
        for n, parts in sorted(slots["Relation"].items()):
            for value, lbl, _ in _values(parts):
                contact.relationships.append(Relationship(value=value, label=lbl, provenance=b.prov(f"Relation {n} - Value", _label_header("Relation", n, parts))))
        for n, parts in sorted(slots["IM"].items()):
            services = _split(parts.get("Service", ""))
            for i, (value, lbl, primary) in enumerate(_values(parts)):
                service = services[i] if i < len(services) else (services[0] if services else None)
                contact.im_handles.append(ServiceHandle(value=value, service=service or None, label=lbl, is_primary=primary, provenance=b.prov(f"IM {n} - Value", _label_header("IM", n, parts))))
        for n, parts in sorted(slots["Event"].items()):
            for value, lbl, _ in _values(parts):
                kind = "anniversary" if (lbl or "").lower() == "anniversary" else "deceased" if is_deceased_label(lbl) else "custom"
                contact.events.append(Event(kind=kind, value=value, label=None if kind == "deceased" else lbl, omit_year=value.startswith("--"), provenance=b.prov(f"Event {n} - Value", _label_header("Event", n, parts))))
        for n, parts in sorted(slots["Custom Field"].items()):
            # One value per slot: a custom field's text may itself contain ":::".
            read_key_value(contact, parts.get("Type", ""), parts.get("Value", ""), b.prov(f"Custom Field {n} - Value", _label_header("Custom Field", n, parts)), b.set)
        if row.get("Gender"):
            b.set("gender", normalize_gender(row["Gender"]), "Gender")
        for n, parts in sorted(slots["Address"].items()):
            contact.addresses.extend(_addresses(parts, b.prov(f"Address {n}", _label_header("Address", n, parts))))

        birthday = row.get("Birthday")
        if birthday:
            contact.events.insert(0, Event(kind="birthday", value=birthday, omit_year=birthday.startswith("--"), provenance=b.prov("Birthday")))
        if row.get("Notes"):
            contact.notes.append(Note(value=row["Notes"], provenance=b.prov("Notes")))
        if row.get("Photo"):
            # A URL on Google's servers: kept as a reference, never fetched automatically.
            contact.photos.append(Photo(value="", uri=row["Photo"], size_bytes=0, provenance=b.prov("Photo")))
        labels, _ = column("Group Membership", "Labels")
        contact.tags = _tags(labels or "")

        if not contact.display_name:
            name, header = column("Name")
            if not name:
                name = " ".join(p for p in (contact.name.prefix, contact.name.first, contact.name.middle, contact.name.last, contact.name.suffix) if p)
                header = "Name"
            b.set("display_name", name or contact.organization.company or (contact.emails[0].value if contact.emails else None) or f"Google Contact {index + 1}", header or "Name")

        metadata = {"row_index": index, **({"import_label": label} if label else {}), **({"file_as": row["File As"]} if row.get("File As") else {})}
        record = SourceRecord(source=SOURCE, source_record_id=record_id, raw_payload=raw_payload, imported_at=now, metadata=metadata)
        return ParsedRecord(source=SOURCE, source_record_id=record_id, raw_payload=raw_payload, fragment=contact, record=record)


def _slots(row: dict[str, str]) -> dict[str, dict[int, dict[str, str]]]:
    """`{"E-mail": {1: {"Type": "* Work", "Value": "a@x ::: b@x"}}}`; `Label` is folded into `Type`."""
    slots: dict[str, dict[int, dict[str, str]]] = defaultdict(lambda: defaultdict(dict))
    for key, value in row.items():
        match = _SLOT.match(key)
        if match and value:
            part = "Type" if match["part"] == "Label" else match["part"]
            slots[match["kind"]][int(match["n"])][part] = value
    return slots


def _label_header(kind: str, n: int, parts: dict[str, str]) -> str | None:
    return f"{kind} {n} - Type" if "Type" in parts else None


def _split(cell: str) -> list[str]:
    return [piece.strip() for piece in cell.split(MULTI_SEPARATOR) if piece.strip()]


def _clean_label(label: str | None) -> tuple[str | None, bool]:
    """`* Work` -> ("Work", primary)."""
    if not label:
        return None, False
    label = label.strip()
    if label.startswith("*"):
        return label.lstrip("* ").strip() or None, True
    return label, False


def _values(parts: dict[str, str]) -> list[tuple[str, str | None, bool]]:
    label, primary = _clean_label(parts.get("Type"))
    return [(value, label, primary and i == 0) for i, value in enumerate(_split(parts.get("Value", "")))]


def _addresses(parts: dict[str, str], prov) -> list[Address]:
    label, primary = _clean_label(parts.get("Type"))
    columns = {field: _split_keep_empty(parts.get(header, "")) for header, field in _ADDRESS_PARTS.items()}
    formatted = _split_keep_empty(parts.get("Formatted", ""))
    out: list[Address] = []
    for i, values in enumerate(zip_longest(formatted, *columns.values(), fillvalue="")):
        fields = {field: (value or None) for field, value in zip(columns, values[1:], strict=True)}
        if not any(fields.values()):
            if not values[0]:
                continue
            fields["street"] = values[0]  # only a formatted block: keep it rather than guess its parts
        out.append(Address(**fields, label=label, is_primary=primary and i == 0, provenance=prov))
    return out


def _split_keep_empty(cell: str) -> list[str]:
    return [piece.strip() for piece in cell.split(MULTI_SEPARATOR)] if cell else []


def _tags(cell: str) -> list[str]:
    tags: list[str] = []
    for label in _split(cell):
        if label.startswith("*"):
            name = label.lstrip("* ").strip()
            if name.lower() in _SKIPPED_SYSTEM_LABELS:
                continue
            label = _SYSTEM_LABELS.get(name.lower(), name)
        if label and label not in tags:
            tags.append(label)
    return tags
