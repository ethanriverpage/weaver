"""Google People API `Person` <-> Weaver's canonical contact.

Mapped both ways: names, nicknames, emails, phones, addresses, organizations (the primary or first
is the current job; others with `current: false` or an end date are past jobs), birthday,
events, relations, URLs, IM clients, biography (notes), genders, user-defined fields (custom fields,
plus how we met, food preferences and deceased under reserved keys) and contact groups (tags).
Anything else stays raw only and is never sent, so a Weaver edit leaves it alone in Google
(`updatePersonFields` lists only what Weaver writes).

A label is Google's `type` (its standard ones lowercased: `home`, `work`, `mobile`, …, or the
user's own). Groups become tags by name; the system groups `starred`, `friends`, `family` and
`coworkers` become `Starred`, `Friends`, `Family` and `Coworkers`, and `myContacts` (on everyone)
is not a tag. Photos are fetched by the connector, since a person only carries a URL.
"""

from __future__ import annotations

import json
from datetime import UTC, datetime
from typing import Any

from app.schemas.contact import (
    Address,
    Contact,
    Event,
    LabeledValue,
    Note,
    PastOrganization,
    RawField,
    Relationship,
    ServiceHandle,
    SourceRecord,
)
from app.services.ingest import FragmentBuilder, ParsedRecord
from app.services.profile_fields import DECEASED_LABEL, is_deceased_label, key_values, normalize_gender, read_key_value

SOURCE = "google_people"
MY_CONTACTS = "contactGroups/myContacts"
SYSTEM_GROUPS = {"contactGroups/starred": "Starred", "contactGroups/friends": "Friends", "contactGroups/family": "Family", "contactGroups/coworkers": "Coworkers"}
# The person fields Weaver writes (updatePersonFields). Photos have their own endpoint.
WRITTEN_FIELDS = ("names", "nicknames", "emailAddresses", "phoneNumbers", "addresses", "organizations", "birthdays", "events", "relations", "urls", "imClients", "biographies", "genders", "userDefined", "memberships")
# Output-only or presentation keys ignored when comparing what Weaver would send with what Google has.
_IGNORED = {"metadata", "formattedType", "formattedValue", "formattedProtocol", "displayName", "displayNameLastFirst", "unstructuredName", "canonicalForm", "contactGroupId"}
_STANDARD_TYPES = {"home", "work", "other", "mobile", "main", "homefax", "workfax", "otherfax", "pager", "workmobile", "workpager", "googlevoice", "blog", "homepage", "profile", "ftp", "reservations", "appinstallpage", "school", "anniversary", "spouse", "child", "mother", "father", "parent", "brother", "sister", "friend", "relative", "domesticpartner", "manager", "assistant", "referredby", "partner"}


def parse_person(person: dict, groups: dict[str, str], *, now: datetime | None = None) -> ParsedRecord:
    record_id = person.get("resourceName")
    if not record_id:
        raise ValueError("Person has no resourceName")
    now = now or datetime.now(UTC)
    raw_payload = json.dumps(person, sort_keys=True, ensure_ascii=False)
    b = FragmentBuilder(SOURCE, record_id, now)
    contact = b.contact
    for key, value in person.items():
        if key not in ("resourceName", "etag", "metadata") and value not in (None, [], {}):
            contact.raw_fields.append(RawField(name=key.upper(), value=json.dumps(value, ensure_ascii=False), line=f"{key}={json.dumps(value, ensure_ascii=False)}", source=SOURCE, source_record_id=record_id))

    name = _first(person, "names")
    for path, key in (("name.prefix", "honorificPrefix"), ("name.first", "givenName"), ("name.middle", "middleName"), ("name.last", "familyName"), ("name.suffix", "honorificSuffix"), ("name.phonetic_first", "phoneticGivenName"), ("name.phonetic_middle", "phoneticMiddleName"), ("name.phonetic_last", "phoneticFamilyName")):
        b.set(path, _text(name.get(key)), f"names[0].{key}")
    orgs = person.get("organizations") or []
    current = [o for o in orgs if not _past(o)]
    org = next((o for o in current if (o.get("metadata") or {}).get("primary")), current[0] if current else {})
    for path, key in (("organization.company", "name"), ("organization.title", "title"), ("organization.department", "department")):
        b.set(path, _text(org.get(key)), f"organizations[0].{key}")
    for i, item in enumerate(orgs):
        if _past(item):
            job = {"company": _text(item.get("name")), "title": _text(item.get("title")), "department": _text(item.get("department")), "start": _partial_date(item.get("startDate")), "end": _partial_date(item.get("endDate"))}
            if any(job.values()):
                contact.past_organizations.append(PastOrganization(**job, provenance=b.prov(f"organizations[{i}]")))
    gender = _first(person, "genders")
    if gender and (value := normalize_gender(_text(gender.get("value")))) and value != "unspecified":
        b.set("gender", value, "genders[0]")
    for i, item in enumerate(person.get("userDefined") or []):
        read_key_value(contact, item.get("key") or "", item.get("value") or "", b.prov(f"userDefined[{i}]"), b.set)
    b.set("nickname", _text(_first(person, "nicknames").get("value")), "nicknames[0]")
    display = _text(name.get("displayName")) or _text(name.get("unstructuredName")) or " ".join(p for p in (contact.name.first, contact.name.last) if p) or contact.organization.company
    emails = person.get("emailAddresses") or []
    b.set("display_name", display or (_text(emails[0].get("value")) if emails else None) or record_id, "names[0].displayName")

    for i, item in enumerate(emails):
        if _text(item.get("value")):
            contact.emails.append(LabeledValue(value=item["value"].strip(), label=_label(item), type="email", is_primary=_primary(item), provenance=b.prov(f"emailAddresses[{i}]")))
    for i, item in enumerate(person.get("phoneNumbers") or []):
        if _text(item.get("value")):
            contact.phones.append(LabeledValue(value=item["value"].strip(), label=_label(item), type="tel", is_primary=_primary(item), provenance=b.prov(f"phoneNumbers[{i}]")))
    for i, item in enumerate(person.get("urls") or []):
        if _text(item.get("value")):
            contact.urls.append(LabeledValue(value=item["value"].strip(), label=_label(item), type="url", is_primary=_primary(item), provenance=b.prov(f"urls[{i}]")))
    for i, item in enumerate(person.get("addresses") or []):
        fields = {"po_box": _text(item.get("poBox")), "extended": _text(item.get("extendedAddress")), "street": _text(item.get("streetAddress")), "city": _text(item.get("city")), "region": _text(item.get("region")), "postal_code": _text(item.get("postalCode")), "country": _text(item.get("country"))}
        if not any(fields.values()) and _text(item.get("formattedValue")):
            fields["street"] = item["formattedValue"].strip()
        if any(fields.values()):
            contact.addresses.append(Address(**fields, country_code=_text(item.get("countryCode")), label=_label(item), is_primary=_primary(item), provenance=b.prov(f"addresses[{i}]")))
    for i, item in enumerate(person.get("relations") or []):
        if _text(item.get("person")):
            contact.relationships.append(Relationship(value=item["person"].strip(), label=_label(item), provenance=b.prov(f"relations[{i}]")))
    for i, item in enumerate(person.get("imClients") or []):
        if _text(item.get("username")):
            contact.im_handles.append(ServiceHandle(value=item["username"].strip(), service=_text(item.get("protocol")), label=_label(item), is_primary=_primary(item), provenance=b.prov(f"imClients[{i}]")))
    birthday = _first(person, "birthdays")
    if birthday:
        value = _date(birthday.get("date")) or _text(birthday.get("text"))
        if value:
            contact.events.append(Event(kind="birthday", value=value, omit_year=value.startswith("--"), provenance=b.prov("birthdays[0]")))
    for i, item in enumerate(person.get("events") or []):
        value = _date(item.get("date"))
        if value:
            label = _label(item)
            kind = "anniversary" if label == "anniversary" else "deceased" if is_deceased_label(label) else "custom"
            contact.events.append(Event(kind=kind, value=value, omit_year=value.startswith("--"), label=label if kind == "custom" else None, provenance=b.prov(f"events[{i}]")))
    for i, item in enumerate(person.get("biographies") or []):
        if _text(item.get("value")):
            contact.notes.append(Note(value=item["value"].replace("\r\n", "\n").strip(), provenance=b.prov(f"biographies[{i}]")))
    tags: list[str] = []
    for item in person.get("memberships") or []:
        group = (item.get("contactGroupMembership") or {}).get("contactGroupResourceName")
        tag = SYSTEM_GROUPS.get(group or "") or groups.get(group or "")
        if tag and tag not in tags:
            tags.append(tag)
    contact.tags = tags

    photo = next((p for p in person.get("photos") or [] if not p.get("default") and p.get("url")), None)
    metadata = {"photo_url": photo["url"] if photo else None, "user_defined": [u.get("key") for u in person.get("userDefined") or []] or None}
    record = SourceRecord(source=SOURCE, source_record_id=record_id, raw_payload=raw_payload, imported_at=now, etag=person.get("etag"), metadata={k: v for k, v in metadata.items() if v})
    return ParsedRecord(source=SOURCE, source_record_id=record_id, raw_payload=raw_payload, fragment=contact, record=record)


def serialize(contact: Contact) -> dict[str, Any]:
    """The person Weaver would have Google hold. Memberships are carried as tag names in `_tags`
    (the connector turns them into group resource names, creating groups as needed)."""
    person: dict[str, Any] = {}
    n = contact.name
    name = {k: v for k, v in {"honorificPrefix": n.prefix, "givenName": n.first, "middleName": n.middle, "familyName": n.last, "honorificSuffix": n.suffix, "phoneticGivenName": n.phonetic_first, "phoneticMiddleName": n.phonetic_middle, "phoneticFamilyName": n.phonetic_last}.items() if v}
    if not name and contact.display_name:
        name = {"unstructuredName": contact.display_name}
    person["names"] = [name] if name else []
    person["nicknames"] = [{"value": contact.nickname}] if contact.nickname else []
    org = {k: v for k, v in {"name": contact.organization.company, "title": contact.organization.title, "department": contact.organization.department}.items() if v}
    past = [{k: v for k, v in {"name": j.company, "title": j.title, "department": j.department, "startDate": _partial_date_obj(j.start), "endDate": _partial_date_obj(j.end), "current": False}.items() if v is not None} for j in contact.past_organizations]
    person["organizations"] = ([org] if org else []) + past
    person["emailAddresses"] = [_typed({"value": e.value}, e.label) for e in contact.emails]
    person["phoneNumbers"] = [_typed({"value": p.value}, p.label) for p in contact.phones]
    person["urls"] = [_typed({"value": u.value}, u.label) for u in contact.urls]
    person["addresses"] = [_typed({k: v for k, v in {"poBox": a.po_box, "extendedAddress": a.extended, "streetAddress": a.street, "city": a.city, "region": a.region, "postalCode": a.postal_code, "country": a.country, "countryCode": a.country_code}.items() if v}, a.label) for a in contact.addresses]
    person["relations"] = [_typed({"person": r.value}, r.label) for r in contact.relationships]
    person["imClients"] = [_typed({k: v for k, v in {"username": h.value, "protocol": h.service}.items() if v}, h.label) for h in contact.im_handles]
    birthday = next((e for e in contact.events if e.kind == "birthday"), None)
    person["birthdays"] = [{"date": _date_obj(birthday.value)} if _date_obj(birthday.value) else {"text": birthday.value}] if birthday else []
    person["events"] = [_typed({"date": _date_obj(e.value)}, "anniversary" if e.kind == "anniversary" else DECEASED_LABEL if e.kind == "deceased" else e.label) for e in contact.events if e.kind in ("anniversary", "deceased", "custom") and _date_obj(e.value)]
    notes = "\n\n".join(note.value for note in contact.notes).strip()
    person["biographies"] = [{"value": notes, "contentType": "TEXT_PLAIN"}] if notes else []
    person["genders"] = [{"value": contact.gender}] if contact.gender else []
    person["userDefined"] = [{"key": key, "value": value} for key, value in key_values(contact, past_jobs=False)]
    person["_tags"] = list(contact.tags)
    return person


def comparable(person: dict, field: str) -> Any:
    """A person field as Weaver compares it: output-only keys dropped, labels folded."""

    def strip(value: Any) -> Any:
        if isinstance(value, dict):
            out = {k: strip(v) for k, v in sorted(value.items()) if k not in _IGNORED and v not in (None, "", [], {})}
            if "type" in out and isinstance(out["type"], str):
                out["type"] = out["type"].lower()
            if "contentType" in out:
                out.pop("contentType")
            return out
        if isinstance(value, list):
            return [strip(v) for v in value]
        if isinstance(value, str):
            return value.replace("\r\n", "\n").strip()
        return value

    return strip(person.get(field) or [])


def _first(person: dict, key: str) -> dict:
    values = person.get(key) or []
    primary = next((v for v in values if (v.get("metadata") or {}).get("primary")), None)
    return primary or (values[0] if values else {})


def _past(org: dict) -> bool:
    """A job that ended: `current: false` or an end date."""
    return org.get("current") is False or bool(org.get("endDate"))


def _primary(item: dict) -> bool:
    return bool((item.get("metadata") or {}).get("primary"))


def _label(item: dict) -> str | None:
    label = _text(item.get("type"))
    if label and label.replace(" ", "").lower() in _STANDARD_TYPES:
        return label.lower()
    return label


def _typed(body: dict, label: str | None) -> dict:
    return {**body, "type": label} if label else body


def _text(value: Any) -> str | None:
    return value.strip() or None if isinstance(value, str) else None


def _date(date: dict | None) -> str | None:
    if not date or not date.get("month") or not date.get("day"):
        return None
    month, day = int(date["month"]), int(date["day"])
    return f"{int(date['year']):04d}-{month:02d}-{day:02d}" if date.get("year") else f"--{month:02d}-{day:02d}"


def _partial_date(date: dict | None) -> str | None:
    """A Google Date that may lack the day or month: `YYYY`, `YYYY-MM` or `YYYY-MM-DD`."""
    if not date or not date.get("year"):
        return None
    out = f"{int(date['year']):04d}"
    if date.get("month"):
        out += f"-{int(date['month']):02d}"
        if date.get("day"):
            out += f"-{int(date['day']):02d}"
    return out


def _partial_date_obj(value: str | None) -> dict | None:
    if not value:
        return None
    try:
        parts = [int(p) for p in value.split("-")]
    except ValueError:
        return None
    return dict(zip(("year", "month", "day"), parts, strict=False))


def _date_obj(value: str) -> dict | None:
    value = value.strip()
    if value.startswith("--") and len(value) == 7:
        return {"month": int(value[2:4]), "day": int(value[5:7])}
    if len(value) == 10 and value[4] == "-" and value[7] == "-" and value.replace("-", "").isdigit():
        return {"year": int(value[:4]), "month": int(value[5:7]), "day": int(value[8:10])}
    return None
