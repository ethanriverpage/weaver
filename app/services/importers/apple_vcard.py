"""vCard importer (Apple Contacts / iCloud exports first, any vCard 2.1–4.0 file in general).

Each card in a file becomes its own source record, keyed by UID (then X-ABUID, then a content
hash), so re-importing a full export updates contacts in place instead of duplicating them.
Every property is kept verbatim as a raw field; what Weaver understands is also mapped to the
canonical model with provenance.
"""

from __future__ import annotations

import base64
import binascii
import hashlib
import json
import re
from collections import defaultdict
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from app.schemas.contact import (
    Address,
    CustomField,
    Event,
    LabeledValue,
    Note,
    PastOrganization,
    Photo,
    Provenance,
    RawField,
    Relationship,
    ServiceHandle,
    SourceRecord,
)
from app.schemas.imports import ImportItem, ImportReport
from app.services.ingest import FragmentBuilder, IngestService, ParsedRecord
from app.services.media import MediaService
from app.services.profile_fields import gender_from_vcard, is_deceased_label
from app.services.vcard.parser import Card, Property, VCardSyntaxError, parse_cards

APPLE_SOURCE = "apple_icloud"
GENERIC_SOURCE = "vcard"
_APPLE_BUILTIN_LABEL = re.compile(r"^_\$!<(.+)>!\$_$")
# TYPE values that describe the transport, not the purpose; they never become labels.
_NON_LABEL_TYPES = {"internet", "voice", "pref", "x400", "msg", "text", "bbs", "modem", "isdn", "video", "pcs", "car", "dom", "intl", "postal", "parcel"}
_TYPE_LABELS = {"cell": "mobile", "iphone": "iphone", "main": "main", "home": "home", "work": "work", "fax": "fax", "pager": "pager", "other": "other"}
_MIDDLE_LABELS = {"middle", "middle name"}


class AppleVCardImporter:
    def __init__(self, ingest: IngestService, media: MediaService) -> None:
        self.ingest = ingest
        self.media = media

    def import_file(self, path: str | Path, *, full_snapshot: bool = False) -> ImportReport:
        path = Path(path)
        return self.import_text(path.read_text(encoding="utf-8-sig"), label=path.name, full_snapshot=full_snapshot)

    def import_text(self, raw_payload: str, *, label: str | None = None, full_snapshot: bool = False) -> ImportReport:
        """Import every card in `raw_payload`.

        With `full_snapshot=True` the payload is treated as a complete export: records of the same
        source that weren't in it are tombstoned (and queued for review), never deleted.
        """
        report = ImportReport(label=label)
        try:
            cards = parse_cards(raw_payload)
        except VCardSyntaxError as exc:
            report.add(ImportItem(index=0, action="failed", error=str(exc)))
            return report.finish()
        if not cards:
            report.add(ImportItem(index=0, action="failed", error="no BEGIN:VCARD … END:VCARD found"))
            return report.finish()

        seen: dict[str, set[str]] = defaultdict(set)
        for card in cards:
            try:
                parsed = self.parse_card(card, label=label)
            except Exception as exc:  # one bad card must not sink the whole file
                report.add(ImportItem(index=card.index, action="failed", display_name=_safe_fn(card), error=f"{type(exc).__name__}: {exc}"))
                continue
            seen[parsed.source].add(parsed.source_record_id)
            report.add(self.ingest.ingest(parsed, index=card.index))

        if full_snapshot:
            next_index = len(cards)
            for source, record_ids in seen.items():
                for item in self.ingest.tombstone_missing(source, record_ids, label=label, start_index=next_index):
                    report.add(item)
                    next_index += 1
        return report.finish()

    # ------------------------------------------------------------------ card -> fragment

    def parse_card(self, card: Card, *, label: str | None = None, source: str | None = None) -> ParsedRecord:
        source = source or _detect_source(card)
        record_id = _record_id(card)
        now = datetime.now(UTC)
        b = FragmentBuilder(source, record_id, now)
        contact = b.contact
        labels = card.group_labels()

        def label_for(prop: Property) -> tuple[str | None, str | None]:
            if prop.group and prop.group in labels:
                return _clean_label(labels[prop.group]), f"{prop.group}.X-ABLabel"
            return _label_from_types(prop.types), None

        def field_name(prop: Property) -> str:
            return f"{prop.group}.{prop.name}" if prop.group else prop.name

        has_n = False
        for prop in card.properties:
            contact.raw_fields.append(RawField(group=prop.group, name=prop.name, params=prop.params, value=prop.value, line=prop.line, source=source, source_record_id=record_id))
            name = prop.name
            if name == "FN":
                b.set("display_name", prop.text.strip(), "FN")
            elif name == "N":
                has_n = True
                parts = prop.components() + [""] * 5
                for path, value in zip(("name.last", "name.first", "name.middle", "name.prefix", "name.suffix"), parts[:5], strict=True):
                    b.set(path, value.strip() or None, "N")
            elif name == "NICKNAME":
                values = prop.list_values()
                b.set("nickname", values[0] if values else None, "NICKNAME")
            elif name == "ORG":
                parts = [p.strip() for p in prop.components()]
                b.set("organization.company", parts[0] if parts else None, "ORG")
                b.set("organization.department", "; ".join(p for p in parts[1:] if p) or None, "ORG")
            elif name == "TITLE":
                b.set("organization.title", prop.text.strip(), "TITLE")
            elif name in {"X-PHONETIC-FIRST-NAME", "X-PHONETIC-MIDDLE-NAME", "X-PHONETIC-LAST-NAME"}:
                b.set("name.phonetic_" + name.split("-")[2].lower(), prop.text.strip(), name)
            elif name in {"EMAIL", "TEL", "URL"}:
                value = prop.text.strip()
                if name == "TEL" and value.lower().startswith("tel:"):
                    value = value[4:]  # vCard 4 `TEL;VALUE=uri:tel:+1…`
                if value:
                    lbl, lbl_field = label_for(prop)
                    target = {"EMAIL": contact.emails, "TEL": contact.phones, "URL": contact.urls}[name]
                    target.append(LabeledValue(value=value, label=lbl, type=name.lower(), is_primary=prop.is_preferred, provenance=b.prov(field_name(prop), lbl_field)))
            elif name == "ADR":
                parts = [p.strip() or None for p in prop.components()] + [None] * 7
                lbl, lbl_field = label_for(prop)
                country_code = next((p.text.strip().lower() for p in card.properties if prop.group and p.group == prop.group and p.name == "X-ABADR"), None)
                contact.addresses.append(Address(po_box=parts[0], extended=parts[1], street=parts[2], city=parts[3], region=parts[4], postal_code=parts[5], country=parts[6], country_code=country_code, label=lbl, is_primary=prop.is_preferred, provenance=b.prov(field_name(prop), lbl_field)))
            elif name in {"X-ABRELATEDNAMES", "RELATED"}:
                lbl, lbl_field = label_for(prop)
                if (lbl or "").lower() in _MIDDLE_LABELS:
                    # Apple exports sometimes carry the middle name as a related name labelled "middle".
                    b.set("name.middle", prop.text.strip(), field_name(prop))
                else:
                    contact.relationships.append(Relationship(value=prop.text.strip(), label=lbl, provenance=b.prov(field_name(prop), lbl_field)))
            elif name in {"BDAY", "X-ABDATE", "ANNIVERSARY", "DEATHDATE"}:
                lbl, lbl_field = label_for(prop)
                kind = "birthday" if name == "BDAY" else "anniversary" if name == "ANNIVERSARY" or (lbl or "").lower() == "anniversary" else "deceased" if name == "DEATHDATE" or is_deceased_label(lbl) else "custom"
                if kind == "deceased":
                    lbl = None
                if name == "ANNIVERSARY" and lbl is None:
                    lbl = "anniversary"  # the same canonical label Apple's X-ABDATE anniversary gets
                value = prop.value.strip()
                omit = _omits_year(prop, value)
                contact.events.append(Event(kind=kind, value=normalize_date(value, omit), label=lbl, omit_year=omit, provenance=b.prov(field_name(prop), lbl_field)))
            elif name == "X-APPLE-OMIT-YEAR" and contact.events:
                # Older exports put the flag on its own line after the date it applies to.
                last = contact.events[-1]
                last.omit_year = last.omit_year or prop.value.strip() in {"1", "1604"}
                last.value = normalize_date(last.value, last.omit_year)
            elif name == "X-ABALTERNATEBIRTHDAY":
                calendar = prop.param("CALSCALE") or prop.param("X-APPLE-CALENDAR")
                contact.events.append(Event(kind="alternate_birthday", value=prop.value.strip(), calendar=calendar, provenance=b.prov(field_name(prop))))
            elif name == "X-SOCIALPROFILE":
                types = prop.types
                # TYPE names the service here, so only an X-ABLabel is a label.
                social_label = _clean_label(labels[prop.group]) if prop.group and prop.group in labels else None
                contact.social_profiles.append(ServiceHandle(value=prop.text.strip(), service=next((t for t in types if t != "pref"), None), username=prop.param("X-USER"), label=social_label, is_primary=prop.is_preferred, provenance=b.prov(field_name(prop))))
            elif name == "IMPP":
                value = prop.text.strip()
                service = prop.param("X-SERVICE-TYPE") or (value.split(":", 1)[0] if ":" in value else None)
                contact.im_handles.append(ServiceHandle(value=value, service=service, label=label_for(prop)[0], is_primary=prop.is_preferred, provenance=b.prov(field_name(prop))))
            elif name == "NOTE":
                if prop.text.strip():
                    contact.notes.append(Note(value=prop.text, provenance=b.prov(field_name(prop))))
            elif name == "CATEGORIES":
                contact.tags.extend(v for v in prop.list_values() if v not in contact.tags)
            elif name == "X-ADDRESSING-GRAMMAR":
                parsed = _parse_jsonish(prop.text)
                b.set("addressing_grammar", parsed, name)
                if isinstance(parsed, dict) and isinstance(parsed.get("pronouns"), dict):
                    b.set("pronouns", parsed["pronouns"], name)
            elif (name == "X-ABSHOWAS" and prop.value.strip().upper() == "COMPANY") or (name == "KIND" and prop.value.strip().lower() == "org"):
                b.set("kind", "org", name)
            elif name == "GENDER":
                sex, text = (prop.components() + [""])[:2]
                b.set("gender", gender_from_vcard(sex, text), name)
            elif name == "X-WEAVER-DECEASED":
                if prop.text.strip().upper() in {"TRUE", "1", "YES"}:
                    b.set("deceased", True, name)
            elif name == "X-WEAVER-HOW-WE-MET":
                b.set("how_we_met", prop.text.strip(), name)
            elif name == "X-WEAVER-FOOD":
                b.set("food_preferences", prop.text.strip(), name)
            elif name == "X-WEAVER-PAST-ORG":
                parts = [p.strip() or None for p in prop.components()] + [None] * 5
                if any(parts[:5]):
                    contact.past_organizations.append(PastOrganization(company=parts[0], title=parts[1], department=parts[2], start=parts[3], end=parts[4], provenance=b.prov(field_name(prop))))
            elif name == "X-WEAVER-CUSTOM":
                parts = prop.components()
                key, value = parts[0].strip(), ";".join(parts[1:]).strip()
                if key and value:
                    contact.custom_fields.append(CustomField(key=key, value=value, provenance=b.prov(field_name(prop))))
            elif name == "PHOTO":
                photo = self._photo(prop, b.prov(field_name(prop)))
                if photo is not None:
                    contact.photos.append(photo)

        if not contact.display_name:
            fallback = " ".join(p for p in (contact.name.prefix, contact.name.first, contact.name.middle, contact.name.last, contact.name.suffix) if p) or contact.organization.company
            b.set("display_name", fallback, "N" if has_n else "ORG")

        metadata = {"uid": _value(card, "UID"), "x_abuid": _value(card, "X-ABUID"), "rev": _value(card, "REV"), "prodid": _value(card, "PRODID"), "version": card.version, "import_label": label, "card_index": card.index}
        record = SourceRecord(source=source, source_record_id=record_id, raw_payload=card.raw, imported_at=now, metadata={k: v for k, v in metadata.items() if v is not None})
        return ParsedRecord(source=source, source_record_id=record_id, raw_payload=card.raw, fragment=contact, record=record)

    def _photo(self, prop: Property, prov: Provenance) -> Photo | None:
        value = prop.value.strip()
        if not value:
            return None
        encoding = (prop.param("ENCODING") or "").lower()
        is_uri = (prop.param("VALUE") or "").lower() == "uri" or bool(re.match(r"^[a-z][a-z0-9+.-]*://", value, re.IGNORECASE))
        mime = None
        data: bytes | None = None
        if value.startswith("data:"):
            header, _, payload = value.partition(",")
            mime = header[5:].split(";")[0] or None
            data = _b64(payload) if ";base64" in header else payload.encode()
        elif encoding in {"b", "base64"} or not is_uri:
            data = _b64(value)
        if not data:
            # A remote reference: keep it, but never fetch it automatically (privacy, SSRF).
            return Photo(value="", uri=value, size_bytes=0, params=prop.params, provenance=prov)
        photo = Photo(value=base64.b64encode(data).decode(), size_bytes=len(data), params=prop.params, mime_type=mime or _mime_from_type(prop), provenance=prov)
        try:
            return self.media.make_exchange_safe(photo, provenance=prov)
        except Exception:  # not an image Pillow can read: keep the bytes untouched
            return photo


# ---------------------------------------------------------------------- helpers


def _detect_source(card: Card) -> str:
    prodid = (_value(card, "PRODID") or "").lower()
    if "apple" in prodid or any(p.name.startswith("X-AB") for p in card.properties):
        return APPLE_SOURCE
    return GENERIC_SOURCE


def _record_id(card: Card) -> str:
    uid = _value(card, "UID")
    if uid:
        return uid
    abuid = _value(card, "X-ABUID")
    if abuid:
        return abuid.split(":", 1)[0].lower()
    # No stable id: fall back to the content. An edited copy will look like a new record, and
    # identifier matching will then queue it as a possible duplicate.
    normalized = "\n".join(line.rstrip() for line in card.raw.splitlines())
    return "sha256:" + hashlib.sha256(normalized.encode()).hexdigest()[:32]


def _value(card: Card, name: str) -> str | None:
    prop = card.first(name)
    return prop.text.strip() if prop and prop.text.strip() else None


def _safe_fn(card: Card) -> str | None:
    try:
        return _value(card, "FN")
    except Exception:
        return None


def _clean_label(label: str) -> str:
    """`_$!<HomePage>!$_` (Apple built-in) -> `homepage`; custom labels are kept as written."""
    match = _APPLE_BUILTIN_LABEL.match(label.strip())
    return match.group(1).lower() if match else label.strip()


def _label_from_types(types: list[str]) -> str | None:
    meaningful = [t for t in types if t not in _NON_LABEL_TYPES]
    if not meaningful:
        return None
    return " ".join(_TYPE_LABELS.get(t, t.removeprefix("x-")) for t in meaningful)


def _omits_year(prop: Property, value: str) -> bool:
    if prop.param("X-APPLE-OMIT-YEAR") is not None:
        return True
    return value.startswith("--")  # vCard 4 date without year (e.g. --1102)


_BASIC_DATE = re.compile(r"^(\d{4})(\d{2})(\d{2})$")
_EXTENDED_DATE = re.compile(r"^(\d{4})-(\d{2})-(\d{2})")
_NO_YEAR_BASIC = re.compile(r"^--(\d{2})(\d{2})$")


def normalize_date(value: str, omit_year: bool) -> str:
    """Canonical event dates: `YYYY-MM-DD`, or `--MM-DD` when the year is unknown (Apple's 1604
    sentinel year, vCard 4 `--MMDD`). Anything else (date-times, partial dates) is kept as written."""
    value = value.strip()
    if match := _NO_YEAR_BASIC.match(value):
        return f"--{match[1]}-{match[2]}"
    if match := _BASIC_DATE.match(value):
        value = f"{match[1]}-{match[2]}-{match[3]}"
    if omit_year and (match := _EXTENDED_DATE.match(value)):
        return f"--{match[2]}-{match[3]}"
    return value


def _b64(text: str) -> bytes | None:
    cleaned = re.sub(r"\s+", "", text)
    if not cleaned:
        return None
    try:
        return base64.b64decode(cleaned + "=" * (-len(cleaned) % 4), validate=True)
    except (binascii.Error, ValueError):
        return None


def _mime_from_type(prop: Property) -> str | None:
    for t in prop.types:
        if t in {"jpeg", "jpg"}:
            return "image/jpeg"
        if t in {"png", "gif", "heic", "webp"}:
            return f"image/{t}"
    return None


def _parse_jsonish(value: str) -> Any:
    try:
        return json.loads(value)
    except json.JSONDecodeError:
        parts: dict[str, str] = {}
        for piece in value.split(";"):
            if "=" in piece:
                key, val = piece.split("=", 1)
                parts[key] = val
        return parts or {"raw": value}
