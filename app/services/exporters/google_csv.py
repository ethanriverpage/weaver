"""Google Contacts CSV exporter, in Google's current export format, for manual import into
Google Contacts.

Every value gets its own numbered slot, and an export of several contacts has as many slots as the
widest contact needs. A primary value's label starts with `* `, and tags become Labels (with
`Starred` as Google's `* starred` and everyone in `* myContacts`). Re-importing the file with
`GoogleCSVImporter` gives back the same canonical contact, except for what Google's format has no
column for: social profiles become websites, the display name is rebuilt from the name parts
(Google's "File As" is a sort key, not a display name), and several notes become one.
"""

from __future__ import annotations

import csv
import io
from collections.abc import Sequence

from app.schemas.contact import Contact
from app.services.profile_fields import DECEASED_LABEL, key_values

NAME_COLUMNS = ["First Name", "Middle Name", "Last Name", "Phonetic First Name", "Phonetic Middle Name", "Phonetic Last Name", "Name Prefix", "Name Suffix", "Nickname", "File As", "Organization Name", "Organization Title", "Organization Department", "Birthday", "Gender", "Notes", "Photo", "Labels"]
_SLOTS = {
    "E-mail": ("Label", "Value"),
    "Phone": ("Label", "Value"),
    "Address": ("Label", "Formatted", "Street", "City", "PO Box", "Region", "Postal Code", "Country", "Extended Address"),
    "Relation": ("Label", "Value"),
    "Website": ("Label", "Value"),
    "Event": ("Label", "Value"),
    "IM": ("Label", "Service", "Value"),
    "Custom Field": ("Label", "Value"),
}
_SYSTEM_TAGS = {"Starred": "* starred", "Friends": "* friends", "Family": "* family", "Coworkers": "* coworkers"}


def _label(label: str | None, primary: bool) -> str:
    return f"* {label or ''}".rstrip() if primary else (label or "")


class GoogleCSVExporter:
    def serialize(self, contact: Contact) -> dict[str, str]:
        """One CSV row (column -> value) with only the slots this contact needs."""
        n, org = contact.name, contact.organization
        row = {
            "First Name": n.first, "Middle Name": n.middle, "Last Name": n.last,
            "Phonetic First Name": n.phonetic_first, "Phonetic Middle Name": n.phonetic_middle, "Phonetic Last Name": n.phonetic_last,
            "Name Prefix": n.prefix, "Name Suffix": n.suffix, "Nickname": contact.nickname,
            "Organization Name": org.company, "Organization Title": org.title, "Organization Department": org.department,
            "Gender": contact.gender,
            "Notes": "\n\n".join(note.value for note in contact.notes),
            "Photo": next((p.uri for p in contact.photos if p.uri), None),
            "Labels": " ::: ".join(["* myContacts", *(_SYSTEM_TAGS.get(tag, tag) for tag in contact.tags)]),
        }
        slots: dict[str, list[dict[str, str | None]]] = {kind: [] for kind in _SLOTS}
        slots["E-mail"] = [{"Label": _label(e.label, e.is_primary), "Value": e.value} for e in contact.emails]
        slots["Phone"] = [{"Label": _label(p.label, p.is_primary), "Value": p.value} for p in contact.phones]
        slots["Address"] = [
            {"Label": _label(a.label, a.is_primary), "Street": a.street, "City": a.city, "PO Box": a.po_box, "Region": a.region, "Postal Code": a.postal_code, "Country": a.country, "Extended Address": a.extended}
            for a in contact.addresses
        ]
        slots["Relation"] = [{"Label": r.label, "Value": r.value} for r in contact.relationships]
        slots["Website"] = [{"Label": _label(u.label, u.is_primary), "Value": u.value} for u in contact.urls]
        slots["Website"] += [{"Label": s.service or s.label, "Value": s.value} for s in contact.social_profiles]
        birthday = next((e for e in contact.events if e.kind == "birthday" and e.label is None), None)
        row["Birthday"] = birthday.value if birthday else None
        slots["Event"] = [{"Label": DECEASED_LABEL if e.kind == "deceased" else e.label or ("Anniversary" if e.kind == "anniversary" else e.kind.replace("_", " ")), "Value": e.value} for e in contact.events if e is not birthday]
        slots["IM"] = [{"Label": _label(h.label, h.is_primary), "Service": h.service, "Value": h.value} for h in contact.im_handles]
        slots["Custom Field"] = [{"Label": key, "Value": value} for key, value in key_values(contact)]
        for kind, entries in slots.items():
            for index, entry in enumerate(entries, start=1):
                for part, value in entry.items():
                    row[f"{kind} {index} - {part}"] = value
        return {key: value for key, value in row.items() if value}

    def serialize_many(self, contacts: Sequence[Contact]) -> str:
        rows = [self.serialize(contact) for contact in contacts]
        counts = {kind: max((_slot_count(row, kind) for row in rows), default=0) for kind in _SLOTS}
        header = list(NAME_COLUMNS)
        for kind, parts in _SLOTS.items():
            header += [f"{kind} {i} - {part}" for i in range(1, counts[kind] + 1) for part in parts]
        buffer = io.StringIO()
        writer = csv.DictWriter(buffer, fieldnames=header, lineterminator="\r\n", extrasaction="raise")
        writer.writeheader()
        writer.writerows(rows)
        return buffer.getvalue()


def _slot_count(row: dict[str, str], kind: str) -> int:
    prefix = f"{kind} "
    return max((int(key[len(prefix):].split(" ", 1)[0]) for key in row if key.startswith(prefix) and key[len(prefix):].split(" ", 1)[0].isdigit()), default=0)
