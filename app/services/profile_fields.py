"""Profile fields: how each one is written to, and read back from, the connectors.

- **gender**: vCard `GENDER` (both profiles), Google `genders`, a line in the Graph notes block.
- **deceased**: a flag, plus the date of death as an event of kind `deceased` when known. vCard
  writes the flag as `X-WEAVER-DECEASED` and the date as `DEATHDATE` (4.0) or an `X-ABDATE`
  labelled "Deceased" (Apple 3.0). In Google and CSV it is a user-defined field and an event.
- **how_we_met**, **food_preferences**, **custom_fields**: `X-WEAVER-*` vCard lines; Google
  `userDefined` (and CSV "Custom Field" columns) under reserved keys; lines in the Graph block.
- **past_organizations**: `X-WEAVER-PAST-ORG` vCard lines, Google `organizations` with
  `current: false`, a reserved CSV custom field, and lines in the Graph block.

Every mapping reads back what it writes, so a round trip through any of them gives back an equal
contact (`tests/test_profile_fields.py`).
"""

from __future__ import annotations

from collections.abc import Iterator

from app.schemas.contact import Contact, CustomField, PastOrganization, Provenance

# Keys Weaver reserves in key/value stores (Google userDefined, CSV custom fields).
HOW_WE_MET = "How we met"
FOOD = "Food preferences"
DECEASED = "Deceased"
PAST_JOB = "Past job"
RESERVED_KEYS = {k.casefold() for k in (HOW_WE_MET, FOOD, DECEASED, PAST_JOB)}
DECEASED_LABEL = "Deceased"  # the label of a deceased event where a date has a label (X-ABDATE, Google, CSV)
_PAST_SEPARATOR = " | "

# vCard 4 GENDER: a sex component (M, F, O, N, U) and free text. Weaver keeps one string.
_TO_SEX = {"male": "M", "female": "F", "other": "O", "none": "N", "unknown": "U"}
_FROM_SEX = {v: k for k, v in _TO_SEX.items()}
COMMON_GENDERS = ("female", "male", "nonbinary", "other", "unknown")


def normalize_gender(value: str | None) -> str | None:
    """The well-known words in lowercase (so "Male" and the vCard's "M" agree); anything else as typed."""
    if value is None or not value.strip():
        return None
    text = value.strip()
    return text.lower() if text.lower() in (*_TO_SEX, *COMMON_GENDERS) else text


def gender_to_vcard(gender: str) -> str:
    sex = _TO_SEX.get(gender.lower())
    return sex if sex else f"O;{gender.replace(';', ',')}"


def gender_from_vcard(sex: str, text: str = "") -> str | None:
    """GENDER's two components (already unescaped) as Weaver's one string."""
    text = text.strip()
    if text:
        return normalize_gender(text)
    return _FROM_SEX.get(sex.strip().upper()) or normalize_gender(sex)


def is_deceased(contact: Contact) -> bool:
    """Marked deceased, or has a date of death."""
    return contact.deceased or any(e.kind == "deceased" for e in contact.events)


def is_deceased_label(label: str | None) -> bool:
    return (label or "").strip().casefold() == DECEASED_LABEL.casefold()


def past_job_text(job: PastOrganization) -> str:
    """One line a key/value store can hold and `past_job_from_text` reads back."""
    parts = [job.company, job.title, job.department, job.start, job.end]
    return _PAST_SEPARATOR.join((p or "").replace("|", "/") for p in parts).rstrip(" |")


def past_job_from_text(text: str, provenance: Provenance) -> PastOrganization | None:
    parts = [p.strip() or None for p in text.split("|")] + [None] * 5
    if not any(parts[:5]):
        return None
    return PastOrganization(company=parts[0], title=parts[1], department=parts[2], start=parts[3], end=parts[4], provenance=provenance)


def key_values(contact: Contact, *, past_jobs: bool = True) -> Iterator[tuple[str, str]]:
    """The profile fields as (key, value) pairs, in a fixed order: reserved keys first, then the
    contact's own custom fields."""
    if contact.how_we_met:
        yield HOW_WE_MET, contact.how_we_met
    if contact.food_preferences:
        yield FOOD, contact.food_preferences
    if contact.deceased:
        yield DECEASED, "yes"
    if past_jobs:
        for job in contact.past_organizations:
            yield PAST_JOB, past_job_text(job)
    for field in contact.custom_fields:
        yield field.key, field.value


def read_key_value(contact: Contact, key: str, value: str, provenance: Provenance, set_scalar) -> None:
    """One (key, value) from a key/value store into a fragment; `set_scalar(path, value, field)`
    is FragmentBuilder.set bound to the record."""
    key, value = key.strip(), value.strip()
    if not key or not value:
        return
    folded = key.casefold()
    if folded == HOW_WE_MET.casefold():
        set_scalar("how_we_met", value, provenance.source_field)
    elif folded == FOOD.casefold():
        set_scalar("food_preferences", value, provenance.source_field)
    elif folded == DECEASED.casefold():
        if value.casefold() in ("yes", "true", "1"):
            set_scalar("deceased", True, provenance.source_field)
    elif folded == PAST_JOB.casefold():
        job = past_job_from_text(value, provenance)
        if job is not None:
            contact.past_organizations.append(job)
    else:
        contact.custom_fields.append(CustomField(key=key, value=value, provenance=provenance))


def graph_lines(contact: Contact) -> list[str]:
    """Readable lines for the Graph notes block (one way: Outlook has no home for these)."""
    lines = []
    if contact.gender:
        lines.append(f"Gender: {contact.gender}")
    if contact.deceased:
        lines.append("Deceased: yes")
    for key, value in key_values(contact, past_jobs=False):
        if key != DECEASED:
            lines.append(f"{key}: {value}")
    for job in contact.past_organizations:
        role = ", ".join(p for p in (job.title, job.department) if p)
        span = "–".join(p for p in (job.start, job.end) if p)
        lines.append("Past job: " + " ".join(p for p in (job.company or "", f"({role})" if role else "", span) if p).strip())
    return lines
