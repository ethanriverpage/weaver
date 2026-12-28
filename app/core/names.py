"""Comparing people's names, for duplicate detection and bulk merge.

Names compare without case, accents, punctuation, middle names or suffixes: "Francis Lund, Jr"
is "Francis Lund", "Zoë O'Brien" is "zoe obrien".
"""

from __future__ import annotations

import re
from collections import Counter
from typing import TYPE_CHECKING

from app.core.identifiers import fold

if TYPE_CHECKING:
    from app.schemas.contact import Contact

SUFFIXES = {"jr", "sr", "ii", "iii", "iv", "v", "md", "phd", "dds", "esq", "cpa", "pe", "rn"}
_WORD = re.compile(r"[a-z0-9]+")


def words(text: str | None) -> list[str]:
    return _WORD.findall(fold(text or "").replace("'", "").replace("’", ""))


def name_key(contact: Contact) -> tuple[str, str] | None:
    """(first, last) as compared. A one-word name ("Nell") is ("nell", ""), so it only matches the
    same one-word name, never "Nell Smith". None when there's no usable name (or an Outlook item id
    stands in for one)."""
    first, last = words(contact.name.first), [w for w in words(contact.name.last) if w not in SUFFIXES]
    if not (first and last):
        found = [w for w in words(contact.display_name) if w not in SUFFIXES]
        if not found or (len(found) == 1 and len(found[0]) > 30):
            return None
        first, last = found[:1], found[1:][-1:]
    return first[0], last[-1] if last else ""


def full_name_key(contact: Contact) -> tuple[str, str] | None:
    """name_key, but only for a first *and* last name: a first name alone is too weak to match on by itself."""
    key = name_key(contact)
    return key if key and key[1] else None


def likely_same_person(contacts: list[Contact]) -> list[Contact]:
    """The contacts in a possible duplicate that look like one person: the most common name, plus anyone not plainly
    somebody else. Plainly somebody else has another first *and* last name, or another name and another company (a
    coworker who shares the office line). Without a name that at least two of them share, there's nothing to go
    by: everyone is kept, in the order given."""
    keys = {c.contact_id: name_key(c) for c in contacts}
    counts = Counter(k for k in keys.values() if k)
    ranked = counts.most_common(2)
    if not ranked or ranked[0][1] < 2 or (len(ranked) > 1 and ranked[1][1] == ranked[0][1]):
        return list(contacts)
    main = ranked[0][0]
    group = [c for c in contacts if keys[c.contact_id] == main]
    companies = {_company(c) for c in group} - {""}

    def someone_else(contact: Contact) -> bool:
        key = keys[contact.contact_id]
        if key is None or key == main:
            return False
        return (key[0] != main[0] and key[1] != main[1]) or bool(companies and _company(contact) and _company(contact) not in companies)

    return [c for c in contacts if not someone_else(c)]


def _company(contact: Contact) -> str:
    return " ".join(words(contact.organization.company))


def companies_agree(contacts: list[Contact]) -> bool:
    """At most one distinct company among them (a blank company agrees with anything)."""
    return len({_company(c) for c in contacts} - {""}) <= 1
