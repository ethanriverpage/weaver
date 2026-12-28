"""Normalization of contact identifiers (emails, phone numbers) for search and matching.

Kept free of database and app imports so Alembic data migrations can use it as well.
"""

from __future__ import annotations

import re
import unicodedata
from collections.abc import Iterable

import phonenumbers

_NON_DIGITS = re.compile(r"\D")


def normalize_email(value: str | None) -> str | None:
    if not value:
        return None
    value = value.strip()
    if value.lower().startswith("mailto:"):
        value = value[7:]
    value = value.strip().lower()
    return value if "@" in value else None


def normalize_phone(value: str | None, default_region: str = "US") -> str | None:
    """Return E.164 (``+14045550142``) when the number parses, else ``+``/digits only.

    Unparseable input still gets a digits-only form, so it stays searchable. ``None`` means there
    are no digits at all.
    """
    if not value:
        return None
    raw = value.strip()
    if raw.lower().startswith("tel:"):
        raw = raw[4:]
    try:
        parsed = phonenumbers.parse(raw, default_region)
        if phonenumbers.is_possible_number(parsed):
            return phonenumbers.format_number(parsed, phonenumbers.PhoneNumberFormat.E164)
    except phonenumbers.NumberParseException:
        pass
    digits = _NON_DIGITS.sub("", raw)
    if not digits:
        return None
    return f"+{digits}" if raw.startswith("+") else digits


def digits_only(value: str) -> str:
    return _NON_DIGITS.sub("", value)


def identifiers_from_canonical(payload: dict, default_region: str = "US") -> list[tuple[str, str]]:
    """(kind, normalized_value) pairs for a contact, from its canonical JSON or ``model_dump()``."""
    seen: set[tuple[str, str]] = set()
    result: list[tuple[str, str]] = []
    for item in payload.get("emails") or []:
        normalized = normalize_email(item.get("value"))
        if normalized and ("email", normalized) not in seen:
            seen.add(("email", normalized))
            result.append(("email", normalized))
    for item in payload.get("phones") or []:
        normalized = normalize_phone(item.get("value"), default_region)
        if normalized and ("phone", normalized) not in seen:
            seen.add(("phone", normalized))
            result.append(("phone", normalized))
    return result


def fold(text: str) -> str:
    """Lowercase without accents, so "Zoë" is found by "zoe"."""
    return "".join(c for c in unicodedata.normalize("NFKD", text.casefold()) if not unicodedata.combining(c))


def search_text(payload: dict) -> str:
    """Everything a contact can be found by (names, organization, every email / phone / address /
    URL / handle, tags, relationships, notes, profile fields and past jobs), folded, one value per line."""
    parts: list[str] = [payload.get("display_name") or "", payload.get("nickname") or ""]
    parts += [v for v in (payload.get("name") or {}).values() if isinstance(v, str)]
    parts += [v for v in (payload.get("organization") or {}).values() if isinstance(v, str)]
    for item in payload.get("phones") or []:
        parts += [item.get("value") or "", digits_only(item.get("value") or "")]
    for key in ("emails", "urls", "relationships", "social_profiles", "im_handles", "notes"):
        parts += [item.get("value") or "" for item in payload.get(key) or []]
    for address in payload.get("addresses") or []:
        parts += [v for k, v in address.items() if isinstance(v, str) and k != "label"]
    parts += payload.get("tags") or []
    # Profile fields
    parts += [payload.get("gender") or "", payload.get("how_we_met") or "", payload.get("food_preferences") or ""]
    for item in payload.get("custom_fields") or []:
        parts += [item.get("key") or "", item.get("value") or ""]
    for job in payload.get("past_organizations") or []:
        parts += [job.get("company") or "", job.get("title") or "", job.get("department") or ""]
    return "\n".join(fold(p.strip()) for p in parts if p and p.strip())


def activity_text(parts: Iterable[str | None]) -> str:
    """The searchable text of a contact's interactions and journal entries: folded, one
    value per line, like `search_text`."""
    return "\n".join(fold(p.strip()) for p in parts if p and p.strip())
