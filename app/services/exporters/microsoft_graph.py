"""Microsoft Graph contact exporter: the importer's mapping in reverse.

Graph has fixed slots (3 emails, 2 business and 2 home phones, one address per kind, …). What
doesn't fit, or has no Graph field at all (social profiles, extra events, custom labels, …), is
written as readable lines in a delimited block at the end of `personalNotes`. The importer strips
that block again, so it never turns into a note and never grows on repeated syncs.

The Weaver `contact_id` goes into a `singleValueExtendedProperty`, for stable linking.
"""

from __future__ import annotations

import re

from app.schemas.contact import Address, Contact
from app.services.profile_fields import graph_lines

# A fixed property-set GUID for Weaver's extended properties (never change it).
WEAVER_PROPERTY_SET = "8f2a64c1-7c3e-4c55-9a52-3b7f0e4d9a11"
WEAVER_ID_PROPERTY = f"String {{{WEAVER_PROPERTY_SET}}} Name WeaverContactId"
BLOCK_START = "---- Weaver (kept in sync, edit in Weaver) ----"
BLOCK_END = "---- end Weaver ----"
_BLOCK = re.compile(r"\n*" + re.escape(BLOCK_START) + r".*?" + re.escape(BLOCK_END) + r"\n*", re.DOTALL)
_NO_YEAR = re.compile(r"^--(\d{2})-(\d{2})$")
_FULL_DATE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
_ADDRESS_KEYS = {"home": "homeAddress", "work": "businessAddress", "business": "businessAddress", "other": "otherAddress"}
_RELATION_KEYS = {"spouse": "spouseName", "manager": "manager", "assistant": "assistantName"}
MAX_EMAILS = 3
MAX_PHONES = 2  # businessPhones and homePhones each
MAX_IM = 3


def strip_weaver_block(notes: str | None) -> str | None:
    """`personalNotes` without the block Weaver appended (used on import)."""
    if not notes:
        return notes
    cleaned = _BLOCK.sub("\n", notes).strip("\n")
    return cleaned or None


class MicrosoftGraphExporter:
    def serialize(self, contact: Contact) -> dict:
        n, org = contact.name, contact.organization
        extra: list[str] = []
        payload: dict = {
            "displayName": contact.display_name,
            "givenName": n.first,
            "middleName": n.middle,
            "surname": n.last,
            "title": n.prefix,
            "generation": n.suffix,
            "nickName": contact.nickname,
            "yomiGivenName": n.phonetic_first,
            "yomiSurname": n.phonetic_last,
            "companyName": org.company,
            "department": org.department,
            "jobTitle": org.title,
            "categories": list(contact.tags),
        }
        if n.phonetic_middle:
            extra.append(f"Phonetic middle name: {n.phonetic_middle}")

        emails = contact.emails
        payload["emailAddresses"] = [{"address": e.value, "name": contact.display_name or e.value} for e in emails[:MAX_EMAILS]]
        for e in emails[MAX_EMAILS:]:
            extra.append(_line("Email", e.label, e.value))
        for e in emails[:MAX_EMAILS]:
            if e.label:
                extra.append(_line("Email label", e.label, e.value))

        mobile, business, home = None, [], []
        for phone in contact.phones:
            label = (phone.label or "").lower()
            if label == "mobile" and mobile is None:
                mobile = phone.value
            elif label in {"work", "business"} and len(business) < MAX_PHONES:
                business.append(phone.value)
            elif label == "home" and len(home) < MAX_PHONES:
                home.append(phone.value)
            else:
                extra.append(_line("Phone", phone.label, phone.value))
        payload.update(mobilePhone=mobile, businessPhones=business, homePhones=home)

        for address in contact.addresses:
            key = _ADDRESS_KEYS.get((address.label or "").lower())
            if key and key not in payload:
                payload[key] = _address(address)
            else:
                extra.append(_line("Address", address.label, _one_line(address)))

        urls = list(contact.urls)
        homepage = next((u for u in urls if (u.label or "").lower() in {"work", "homepage", "profile"}), urls[0] if urls else None)
        payload["businessHomePage"] = homepage.value if homepage else None
        extra += [_line("Website", u.label, u.value) for u in urls if u is not homepage]

        children: list[str] = []
        for relation in contact.relationships:
            label = (relation.label or "").lower()
            key = _RELATION_KEYS.get(label)
            if label == "child":
                children.append(relation.value)
            elif key and key not in payload:
                payload[key] = relation.value
            else:
                extra.append(_line("Related", relation.label, relation.value))
        payload["children"] = children

        birthday = next((e for e in contact.events if e.kind == "birthday" and e.label is None), None)
        if birthday and (graph_date := _graph_date(birthday.value)):
            payload["birthday"] = graph_date
        else:
            birthday = None
        for event in contact.events:
            if event is not birthday:
                extra.append(_line("Date", event.label or event.kind.replace("_", " "), event.value + (f" ({event.calendar})" if event.calendar else "")))

        payload["imAddresses"] = [h.value for h in contact.im_handles[:MAX_IM]]
        extra += [_line("IM", h.service, h.value) for h in contact.im_handles[MAX_IM:]]
        extra += [_line("Profile", h.service or h.label, h.value) for h in contact.social_profiles]
        if contact.kind == "org":
            extra.append("Kind: organization")
        extra += graph_lines(contact)  # profile fields: readable in Outlook, edited in Weaver

        notes = "\n\n".join(note.value for note in contact.notes)
        if extra:
            block = "\n".join([BLOCK_START, *extra, BLOCK_END])
            notes = f"{notes}\n\n{block}" if notes else block
        payload["personalNotes"] = notes or None
        payload["singleValueExtendedProperties"] = [{"id": WEAVER_ID_PROPERTY, "value": contact.contact_id}]
        return payload


def _line(kind: str, label: str | None, value: str) -> str:
    return f"{kind} ({label}): {value}" if label else f"{kind}: {value}"


def _address(address: Address) -> dict:
    street = "\n".join(p for p in (address.po_box, address.extended, address.street) if p) if (address.po_box or address.extended) else address.street
    return {"street": street, "city": address.city, "state": address.region, "postalCode": address.postal_code, "countryOrRegion": address.country}


def _one_line(address: Address) -> str:
    return ", ".join(p.replace("\n", ", ") for p in (address.po_box, address.extended, address.street, address.city, address.region, address.postal_code, address.country) if p)


def _graph_date(value: str) -> str | None:
    """Graph birthdays are DateTimeOffsets; a missing year uses Outlook's 1604 sentinel."""
    if match := _NO_YEAR.match(value):
        return f"1604-{match[1]}-{match[2]}T11:59:00Z"
    if _FULL_DATE.match(value):
        return f"{value}T11:59:00Z"
    return None
