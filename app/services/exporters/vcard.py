"""vCard exporters.

- **apple** (vCard 3.0): what Apple Contacts / iCloud write. Labels are `itemN.X-ABLabel`
  (Apple's `_$!<…>!$_` built-ins where one exists), missing years use the 1604 sentinel, and
  unknown `X-*` lines from an Apple source record are replayed verbatim.
- **generic** (vCard 4.0) for DAVx5, Thunderbird and other RFC 6350 clients: `TYPE=` labels,
  `PREF=1`, `KIND`, `--MMDD` dates, `ANNIVERSARY`, `RELATED`, `IMPP`, `data:` photos. Labels
  vCard 4 can't express are still written as `itemN.X-ABLabel`, which DAVx5 understands.

Re-importing either export through `AppleVCardImporter` gives back an equal canonical contact
(`tests/test_roundtrip.py`).
"""

from __future__ import annotations

import json
import re
from collections.abc import Sequence
from typing import Literal

from app.schemas.contact import Contact, Event, Photo, RawField
from app.services.profile_fields import DECEASED_LABEL, gender_to_vcard
from app.services.vcard.writer import CardWriter, escape_text, structured, text_list

Profile = Literal["apple", "generic"]
PRODID = "-//Weaver//Weaver CRM//EN"
APPLE_SOURCES = {"apple_icloud", "vcard", "carddav"}  # cards whose unknown X-* lines are replayed

# Canonical lowercase label -> Apple built-in (`_$!<HomePage>!$_` imports back as "homepage").
_APPLE_BUILTINS = {name.lower(): name for name in ("HomePage", "Home", "Work", "Other", "Mobile", "Main", "HomeFax", "WorkFax", "Pager", "School", "Anniversary", "Spouse", "Partner", "Mother", "Father", "Parent", "Brother", "Sister", "Child", "Friend", "Assistant", "Manager")}
# Canonical label word -> TYPE value, per profile and property. A label becomes TYPE params only if
# every word maps (so it imports back identically); anything else is an X-ABLabel.
_APPLE_TYPES = {
    "TEL": {"mobile": "CELL", "iphone": "IPHONE", "main": "MAIN", "home": "HOME", "work": "WORK", "fax": "FAX", "pager": "PAGER", "other": "OTHER"},
    "EMAIL": {"home": "HOME", "work": "WORK", "other": "OTHER"},
    "ADR": {"home": "HOME", "work": "WORK", "other": "OTHER"},
    "URL": {"home": "HOME", "work": "WORK", "other": "OTHER"},
    "IMPP": {"home": "HOME", "work": "WORK", "other": "OTHER"},
}
_GENERIC_TYPES = {
    "TEL": {"mobile": "cell", "home": "home", "work": "work", "fax": "fax", "pager": "pager"},
    "EMAIL": {"home": "home", "work": "work"},
    "ADR": {"home": "home", "work": "work"},
    "URL": {"home": "home", "work": "work"},
    "IMPP": {"home": "home", "work": "work"},
    "RELATED": {t: t for t in ("contact", "acquaintance", "friend", "met", "co-worker", "colleague", "co-resident", "neighbor", "child", "parent", "sibling", "spouse", "kin", "muse", "crush", "date", "sweetheart", "me", "agent", "emergency")},
}
# X-* properties the exporter writes itself from canonical data; every other X-* line from an
# Apple source record is replayed as it was.
_REGENERATED = {"X-ABLABEL", "X-ABADR", "X-ABRELATEDNAMES", "X-ABDATE", "X-PHONETIC-FIRST-NAME", "X-PHONETIC-MIDDLE-NAME", "X-PHONETIC-LAST-NAME", "X-SOCIALPROFILE", "X-ADDRESSING-GRAMMAR", "X-ABSHOWAS", "X-APPLE-OMIT-YEAR", "X-ABALTERNATEBIRTHDAY", "X-WEAVER-HOW-WE-MET", "X-WEAVER-FOOD", "X-WEAVER-CUSTOM", "X-WEAVER-PAST-ORG", "X-WEAVER-DECEASED"}
_FULL_DATE = re.compile(r"^(\d{4})-(\d{2})-(\d{2})$")
_NO_YEAR = re.compile(r"^--(\d{2})-(\d{2})$")


class VCardExporter:
    def __init__(self, profile: Profile = "apple") -> None:
        self.profile = profile
        self.version = "3.0" if profile == "apple" else "4.0"
        self.types = _APPLE_TYPES if profile == "apple" else _GENERIC_TYPES

    def serialize(self, contact: Contact) -> str:
        w = CardWriter(self.version)
        apple = self.profile == "apple"
        w.add("PRODID", PRODID)
        if not apple and contact.kind == "org":
            w.add("KIND", "org")
        n = contact.name
        # Apple shows a middle name in N as part of everyone's displayed name. A related name labelled
        # "middle" keeps it on the card without that, and the importer reads it back as the middle name.
        beside = apple and bool(n.middle) and bool(n.first or n.last)
        w.add("N", structured(n.last, n.first, None if beside else n.middle, n.prefix, n.suffix))
        w.add("FN", escape_text(contact.display_name or contact.organization.company or ""))
        if contact.nickname:
            w.add("NICKNAME", escape_text(contact.nickname))
        for field, name in (("phonetic_first", "X-PHONETIC-FIRST-NAME"), ("phonetic_middle", "X-PHONETIC-MIDDLE-NAME"), ("phonetic_last", "X-PHONETIC-LAST-NAME")):
            if getattr(n, field):
                w.add(name, escape_text(getattr(n, field)))
        org = contact.organization
        if org.company or org.department:
            w.add("ORG", structured(org.company, org.department) if org.department else escape_text(org.company or ""))
        if org.title:
            w.add("TITLE", escape_text(org.title))
        if apple and contact.kind == "org":
            w.add("X-ABShowAs", "COMPANY")
        if contact.gender:
            sex = gender_to_vcard(contact.gender)
            w.add("GENDER", structured("O", contact.gender) if ";" in sex else sex)

        for email in contact.emails:
            self._labeled(w, "EMAIL", escape_text(email.value), email.label, email.is_primary, extra_types=["INTERNET"] if apple else [])
        for phone in contact.phones:
            self._labeled(w, "TEL", escape_text(phone.value), phone.label, phone.is_primary)
        for address in contact.addresses:
            value = structured(address.po_box, address.extended, address.street, address.city, address.region, address.postal_code, address.country)
            group = self._labeled(w, "ADR", value, address.label, address.is_primary, force_group=bool(address.country_code))
            if address.country_code:
                w.add("X-ABADR", escape_text(address.country_code), group=group)
        for url in contact.urls:
            self._labeled(w, "URL", escape_text(url.value), url.label, url.is_primary)
        if beside:
            group = w.next_group()
            w.add("X-ABRELATEDNAMES", escape_text(n.middle), group=group)
            w.add("X-ABLabel", "middle", group=group)
        for relation in contact.relationships:
            if apple:
                group = w.next_group()
                w.add("X-ABRELATEDNAMES", escape_text(relation.value), group=group)
                if relation.label:
                    w.add("X-ABLabel", self._ab_label(relation.label), group=group)
            else:
                self._labeled(w, "RELATED", escape_text(relation.value), relation.label, False, params=[("VALUE", "text")])
        for event in contact.events:
            self._event(w, event)
        for handle in contact.social_profiles:
            params = [("TYPE", handle.service)] if handle.service else []
            if handle.username:
                params.append(("X-USER", handle.username))
            if handle.is_primary:
                params.append(("TYPE", "pref") if apple else ("PREF", "1"))
            group = w.next_group() if handle.label else None
            w.add("X-SOCIALPROFILE", escape_text(handle.value), params, group=group)
            if handle.label:
                w.add("X-ABLabel", self._ab_label(handle.label), group=group)
        for handle in contact.im_handles:
            params = [("X-SERVICE-TYPE", handle.service)] if handle.service else []
            self._labeled(w, "IMPP", escape_text(handle.value), handle.label, handle.is_primary, params=params)
        if contact.addressing_grammar or contact.pronouns:
            grammar = contact.addressing_grammar or {"pronouns": contact.pronouns}
            w.add("X-ADDRESSING-GRAMMAR", escape_text(json.dumps(grammar, ensure_ascii=False, separators=(",", ":"))))
        self._profile(w, contact)
        for note in contact.notes:
            w.add("NOTE", escape_text(note.value))
        if contact.tags:
            w.add("CATEGORIES", text_list(contact.tags))
        for photo in contact.photos:
            self._photo(w, photo)
        w.add("UID", escape_text(self._uid(contact)))
        if apple:
            self._replay_raw(w, contact)
        return w.render()

    def serialize_many(self, contacts: Sequence[Contact]) -> str:
        return "".join(self.serialize(contact) for contact in contacts)

    # ------------------------------------------------------------------ pieces

    def _labeled(self, w: CardWriter, name: str, value: str, label: str | None, primary: bool, *, extra_types: Sequence[str] = (), params: Sequence[tuple[str, str]] = (), force_group: bool = False) -> str | None:
        """Write a value with its label as TYPE params when that imports back identically,
        otherwise as an `itemN.X-ABLabel`. Returns the group used, if any."""
        type_params = self._type_params(name, label)
        out = [*params, *(("TYPE", t) for t in extra_types)]
        group = None
        if label and type_params is None:
            group = w.next_group()
        elif type_params:
            out += [("TYPE", t) for t in type_params]
        if primary:
            out.append(("TYPE", "pref") if self.profile == "apple" else ("PREF", "1"))
        if force_group and group is None:
            group = w.next_group()
        w.add(name, value, out, group=group)
        if label and type_params is None:
            w.add("X-ABLabel", self._ab_label(label), group=group)
        return group

    def _type_params(self, name: str, label: str | None) -> list[str] | None:
        if not label:
            return []
        mapping = self.types.get(name, {})
        words = label.split(" ")
        if all(word in mapping for word in words):
            return [mapping[word] for word in words]
        return None

    def _ab_label(self, label: str) -> str:
        builtin = _APPLE_BUILTINS.get(label)
        return f"_$!<{builtin}>!$_" if builtin and label == label.lower() else escape_text(label)

    def _profile(self, w: CardWriter, contact: Contact) -> None:
        """Profile fields with no standard property, as namespaced lines."""
        if contact.deceased:
            w.add("X-WEAVER-DECEASED", "TRUE")
        if contact.how_we_met:
            w.add("X-WEAVER-HOW-WE-MET", escape_text(contact.how_we_met))
        if contact.food_preferences:
            w.add("X-WEAVER-FOOD", escape_text(contact.food_preferences))
        for job in contact.past_organizations:
            w.add("X-WEAVER-PAST-ORG", structured(job.company, job.title, job.department, job.start, job.end))
        for field in contact.custom_fields:
            w.add("X-WEAVER-CUSTOM", structured(field.key, field.value))

    def _event(self, w: CardWriter, event: Event) -> None:
        apple = self.profile == "apple"
        if event.kind == "alternate_birthday":
            params = [("CALSCALE", event.calendar)] if event.calendar else []
            w.add("X-ABALTERNATEBIRTHDAY", event.value, params)  # kept as imported (structured, unescaped)
            return
        value, params = self._date(event.value, event.omit_year)
        if event.kind == "birthday" and event.label is None:
            w.add("BDAY", value, params)
            return
        if not apple and event.kind == "anniversary" and event.label == "anniversary":
            w.add("ANNIVERSARY", value, params)
            return
        if not apple and event.kind == "deceased":
            w.add("DEATHDATE", value, params)
            return
        label = DECEASED_LABEL if event.kind == "deceased" else event.label
        group = w.next_group()
        w.add("X-ABDATE", value, params, group=group)
        if label:
            w.add("X-ABLabel", self._ab_label(label), group=group)

    def _date(self, value: str, omit_year: bool) -> tuple[str, list[tuple[str, str]]]:
        if self.profile == "apple":
            if match := _NO_YEAR.match(value):
                return f"1604-{match[1]}-{match[2]}", [("X-APPLE-OMIT-YEAR", "1604")]
            return value, []
        if match := _NO_YEAR.match(value):
            return f"--{match[1]}{match[2]}", []
        if match := _FULL_DATE.match(value):
            return f"{match[1]}{match[2]}{match[3]}", []
        return value, [("VALUE", "text")]

    def _photo(self, w: CardWriter, photo: Photo) -> None:
        if not photo.value:
            if photo.uri:
                w.add("PHOTO", photo.uri, [("VALUE", "uri")] if self.profile == "apple" else [])
            return
        mime = photo.mime_type or "image/jpeg"
        if self.profile == "apple":
            w.add("PHOTO", photo.value, [("ENCODING", "b"), ("TYPE", mime.split("/")[-1].upper())])
        else:
            w.add("PHOTO", f"data:{mime};base64,{photo.value}")

    def _uid(self, contact: Contact) -> str:
        """Keep the source's UID so re-importing the export updates the same record."""
        for record in contact.source_records:
            if record.source in APPLE_SOURCES and record.metadata.get("uid"):
                return record.metadata["uid"]
        return contact.contact_id

    def _replay_raw(self, w: CardWriter, contact: Contact) -> None:
        apple_raw = [f for f in contact.raw_fields if f.source in APPLE_SOURCES]
        unknown = [f for f in apple_raw if f.name.startswith("X-") and f.name.upper() not in _REGENERATED]
        labels = {f.group: f for f in apple_raw if f.group and f.name.upper() == "X-ABLABEL"}
        renamed: dict[str, str] = {}
        for field in unknown:
            if not field.group:
                w.add_raw(field.line)
                continue
            if field.group not in renamed:
                renamed[field.group] = w.next_group()
                if field.group in labels:
                    w.add_raw(_regroup(labels[field.group], renamed[field.group]))
            w.add_raw(_regroup(field, renamed[field.group]))


def _regroup(field: RawField, group: str) -> str:
    """The raw line with its `itemN.` prefix renamed, so it can't collide with exported groups."""
    prefix = f"{field.group}."
    line = field.line
    return f"{group}.{line[len(prefix):]}" if line.lower().startswith(prefix.lower()) else line
