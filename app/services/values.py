"""One list value per thing, owned by every source that has it.

A contact's list values (emails, phones, addresses, …) each carry `provenance`, the source record
the value came from. When two sources of the same contact have the same value (an email in both
the Apple card and the Google row, say, typically after a merge), the contact keeps ONE item for
it: the first source's item, with the other sources listed in `also_from`.

That keeps ownership honest in both directions:
- exports, CardDAV and Graph see the value once;
- a re-import or removal of one record takes a value away only when no other source still has it
  (the next owner is promoted to `provenance`).

Values are matched by identity, not spelling: emails ignoring case, phones by number (E.164 plus
extension), addresses by their normalized parts, and so on. Two items from the SAME record are
never folded together, so a single card's own repetition round-trips exactly.
"""

from __future__ import annotations

import re
import unicodedata
from collections.abc import Callable, Iterable
from typing import Any

import phonenumbers

from app.core.identifiers import normalize_email
from app.schemas.contact import Provenance

_SPACE = re.compile(r"\s+")


def _text(value: Any) -> str:
    return _SPACE.sub(" ", unicodedata.normalize("NFKC", str(value or ""))).strip().casefold()


def _phone(value: str, region: str) -> str:
    raw = value.strip()
    if raw.lower().startswith("tel:"):
        raw = raw[4:]
    try:
        parsed = phonenumbers.parse(raw, region)
        if phonenumbers.is_possible_number(parsed):
            number = phonenumbers.format_number(parsed, phonenumbers.PhoneNumberFormat.E164)
            return f"{number};ext={parsed.extension}" if parsed.extension else number
    except phonenumbers.NumberParseException:
        pass
    return "".join(ch for ch in raw if ch.isdigit() or ch in "+;,") or _text(raw)


def value_key(field: str, item: Any, region: str = "US") -> tuple:
    """What makes two items of `field` the same value."""
    if field == "emails":
        return (normalize_email(item.value) or _text(item.value),)
    if field == "phones":
        return (_phone(item.value, region),)
    if field == "urls":
        return (_text(item.value).rstrip("/"),)
    if field == "addresses":
        return tuple(_text(getattr(item, part)) for part in ("po_box", "extended", "street", "city", "region", "postal_code", "country"))
    if field == "relationships":
        return (_text(item.label), _text(item.value))
    if field == "events":
        return (item.kind, _text(item.label), _text(item.value), item.calendar)
    if field == "notes":
        return (_text(item.value),)
    if field == "photos":
        return (item.value or item.uri or "",)
    if field in ("social_profiles", "im_handles"):
        return (_text(item.service), _text(item.username or item.value))
    if field == "custom_fields":
        return (_text(item.key), _text(item.value))
    if field == "past_organizations":
        return tuple(_text(getattr(item, part)) for part in ("company", "title", "department", "start", "end"))
    return (repr(item),)


def owners(item: Any) -> list[Provenance]:
    """Every source record that has this value, primary first."""
    primary = getattr(item, "provenance", None)
    return ([primary] if primary is not None else []) + list(getattr(item, "also_from", []) or [])


def _record(provenance: Provenance) -> tuple[str, str]:
    return (provenance.source, provenance.source_record_id)


def _absorb(into: Any, other: Any) -> None:
    """Add `other`'s sources to `into` (and fill in what `into` lacks: a label, primary)."""
    known = {_record(p) for p in owners(into)}
    for provenance in owners(other):
        if _record(provenance) not in known:
            into.also_from.append(provenance)
            known.add(_record(provenance))
    if hasattr(into, "label") and not into.label and getattr(other, "label", None):
        into.label = other.label
    if hasattr(into, "is_primary") and getattr(other, "is_primary", False):
        into.is_primary = True


def collapse(field: str, items: Iterable[Any], region: str = "US") -> list[Any]:
    """Fold items with the same value but different sources into the first of them.
    Items without provenance (unknown origin) and items from one record are left as they are."""
    result: list[Any] = []
    by_key: dict[tuple, list[Any]] = {}
    for item in items:
        if getattr(item, "provenance", None) is None:
            result.append(item)
            continue
        key = value_key(field, item, region)
        records = {_record(p) for p in owners(item)}
        target = next((kept for kept in by_key.get(key, []) if not records & {_record(p) for p in owners(kept)}), None)
        if target is None:
            by_key.setdefault(key, []).append(item)
            result.append(item)
        else:
            _absorb(target, item)
    return result


def release(items: Iterable[Any], owned: Callable[[Provenance | None], bool]) -> list[Any]:
    """Withdraw one record's claim: its sole-owned values go, shared ones pass to the next owner."""
    kept: list[Any] = []
    for item in items:
        primary = getattr(item, "provenance", None)
        if primary is None:
            if not owned(None):
                kept.append(item)
            continue
        remaining = [p for p in owners(item) if not owned(p)]
        if not remaining:
            continue
        if len(remaining) != len(owners(item)):
            item.provenance, item.also_from = remaining[0], remaining[1:]
        kept.append(item)
    return kept


def reapply(field: str, existing: Iterable[Any], fragment: Iterable[Any], owned: Callable[[Provenance | None], bool], region: str = "US") -> list[Any]:
    """A record was re-imported: replace what it says about `field`, keep everyone else's claims.

    Values where the record is the primary owner are updated in place from its new items (keeping
    their other owners); values it no longer has pass to their next owner or go; values it only
    co-owns are re-claimed only if it still has them. New values are added, folding into an
    existing item when another source already has the same value."""
    fresh = list(fragment)
    result: list[Any] = []
    for item in existing:
        primary = getattr(item, "provenance", None)
        if primary is None:
            if not owned(None):
                result.append(item)
            continue
        others = [p for p in item.also_from if not owned(p)]
        if owned(primary):
            key = value_key(field, item, region)
            match = next((new for new in fresh if value_key(field, new, region) == key), None)
            if match is not None:
                fresh.remove(match)
                updated = match.model_copy(deep=True)
                updated.also_from = others
                result.append(updated)
            elif others:
                item.provenance, item.also_from = others[0], others[1:]
                result.append(item)
            continue
        item.also_from = others
        result.append(item)
    return collapse(field, result + fresh, region)
