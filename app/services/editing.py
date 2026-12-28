"""Editing contacts by hand: field-level edits, creating a contact, and the rules that keep
provenance honest when you change something a source owns.

- A changed scalar is owned by the editor (`manual` from the console, `agent` + token label from
  the agent API), so a later import that changes it opens a conflict instead of overwriting it.
- A new list item is owned by the editor. A changed list item becomes the editor's.
- Removing or replacing a value a source owns removes it from the canonical contact; the next
  export to that source removes it there. Until then (and for sources Weaver never writes to, such
  as file imports) a `Suppression` keeps a re-import of that record from bringing it back.
- Editing a field closes its open conflicts: you decided.
"""

from __future__ import annotations

import json
import re
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import UTC, date, datetime
from typing import Any, Literal

from pydantic import Field, ValidationError

from app.core.change_context import changing
from app.core.identifiers import identifiers_from_canonical
from app.core.storage import ContactStore, StaleWrite
from app.schemas.base import Schema
from app.schemas.contact import (
    Address,
    Contact,
    CustomField,
    Event,
    LabeledValue,
    Name,
    Note,
    Organization,
    PastOrganization,
    Provenance,
    Relationship,
    ServiceHandle,
    Suppression,
)
from app.services.ingest import (
    MANUAL_SOURCE,
    SCALAR_DEFAULTS,
    SCALAR_FIELDS,
    _conflict_value,
    get_path,
    list_key,
    open_name_review,
    same_name_elsewhere,
    set_path,
)
from app.services.profile_fields import normalize_gender
from app.services.reviews import ReviewQueueService
from app.services.sync.engine import RESTORED
from app.services.values import owners, value_key

EditableList = Literal["emails", "phones", "addresses", "urls", "relationships", "events", "notes", "social_profiles", "im_handles", "custom_fields", "past_organizations"]
EDITABLE_LISTS = ("emails", "phones", "addresses", "urls", "relationships", "events", "notes", "social_profiles", "im_handles", "custom_fields", "past_organizations")
EDITABLE_SCALARS = (
    "display_name",
    "name.prefix",
    "name.first",
    "name.middle",
    "name.last",
    "name.suffix",
    "name.phonetic_first",
    "name.phonetic_middle",
    "name.phonetic_last",
    "organization.company",
    "organization.department",
    "organization.title",
    "nickname",
    "kind",
    "gender",
    "deceased",
    "how_we_met",
    "food_preferences",
)
NAME_PATHS = ("name.prefix", "name.first", "name.middle", "name.last", "name.suffix", "nickname", "organization.company", "kind")
EVENT_KINDS = ("birthday", "anniversary", "alternate_birthday", "deceased", "custom")
_PARTIAL_DATE = re.compile(r"^\d{4}(-\d{2}(-\d{2})?)?$")
LIST_TYPES = {"emails": "email", "phones": "tel", "urls": "url"}
MAX_TAG = 200


class ItemInput(Schema):
    """One list item as the console or an agent writes it (no provenance). Which fields apply
    depends on the list: `value` and `label` for emails, phones, URLs, notes and relationships; the
    address parts for addresses; `kind`, `value` (`YYYY-MM-DD`, or `MM-DD` with `omit_year`) and
    `label` for events; `service`, `username`, `value` and `label` for social profiles and IM;
    `key` and `value` for custom fields; `company`, `title`, `department`, `start` and `end`
    (`YYYY`, `YYYY-MM` or `YYYY-MM-DD`) for past jobs."""

    value: str | None = Field(default=None, max_length=4000)
    label: str | None = Field(default=None, max_length=200)
    is_primary: bool | None = None
    po_box: str | None = None
    extended: str | None = None
    street: str | None = None
    city: str | None = None
    region: str | None = None
    postal_code: str | None = None
    country: str | None = None
    country_code: str | None = None
    kind: str | None = None
    omit_year: bool | None = None
    calendar: str | None = None
    service: str | None = None
    username: str | None = None
    key: str | None = Field(default=None, max_length=200)
    company: str | None = Field(default=None, max_length=500)
    title: str | None = Field(default=None, max_length=500)
    department: str | None = Field(default=None, max_length=500)
    start: str | None = None
    end: str | None = None


class ListEdit(Schema):
    field: EditableList
    op: Literal["add", "update", "remove"]
    index: int | None = Field(default=None, ge=0, description="update / remove: the item's position in the version you read (the If-Match ETag).")
    current: ItemInput | None = Field(default=None, description="update / remove: the item as you read it. If the item at `index` is a different value, the edit is refused (409).")
    item: ItemInput | None = Field(default=None, description="add / update: the new item.")


class ContactPatch(Schema):
    """A field-level edit. Everything is optional; what's left out is unchanged."""

    set: dict[str, Any] = Field(default_factory=dict, description="Scalars by dotted path (`name.first`, `organization.title`, `nickname`, `display_name`, `kind`, …). `null` or an empty string clears one.", examples=[{"organization.title": "Engineer", "nickname": None}])
    lists: list[ListEdit] = Field(default_factory=list, description="List edits. Indexes refer to the version you read, so several edits to one list don't shift each other.")
    tags: list[str] | None = Field(default=None, description="The contact's complete set of tags (replaces them).")


class ContactDraft(Schema):
    """A new contact typed in by hand."""

    display_name: str | None = None
    name: Name = Field(default_factory=Name)
    organization: Organization = Field(default_factory=Organization)
    nickname: str | None = None
    kind: Literal["individual", "org"] = "individual"
    emails: list[ItemInput] = Field(default_factory=list)
    phones: list[ItemInput] = Field(default_factory=list)
    addresses: list[ItemInput] = Field(default_factory=list)
    urls: list[ItemInput] = Field(default_factory=list)
    relationships: list[ItemInput] = Field(default_factory=list)
    events: list[ItemInput] = Field(default_factory=list)
    notes: list[ItemInput] = Field(default_factory=list)
    social_profiles: list[ItemInput] = Field(default_factory=list)
    im_handles: list[ItemInput] = Field(default_factory=list)
    gender: str | None = None
    deceased: bool = False
    how_we_met: str | None = None
    food_preferences: str | None = None
    custom_fields: list[ItemInput] = Field(default_factory=list)
    past_organizations: list[ItemInput] = Field(default_factory=list)
    tags: list[str] = Field(default_factory=list)


class EditError(ValueError):
    """The edit is invalid (422)."""


class StaleItem(Exception):
    """An indexed edit doesn't match the item there now (409)."""


class NotEditable(Exception):
    """The contact is merged or deleted (409)."""


@dataclass(frozen=True, slots=True)
class Editor:
    """Who is editing: the console operator (`manual`) or an agent token (`agent`, label)."""

    source: str
    record_id: str | None = None  # None: the contact's own id (manual edits)
    actor: str = "operator"

    def provenance(self, contact: Contact, field: str, now: datetime) -> Provenance:
        return Provenance(source=self.source, source_record_id=self.record_id or contact.contact_id, source_field=field, imported_at=now)

    def owns(self, provenance: Provenance | None, contact: Contact) -> bool:
        return provenance is not None and provenance.source == self.source and provenance.source_record_id == (self.record_id or contact.contact_id)


MANUAL = Editor(MANUAL_SOURCE)
EDIT_SOURCES = (MANUAL_SOURCE, "agent")


def derived_display_name(contact: Contact) -> str | None:
    """What a contact is called when nobody chose a display name. A company goes by its company name,
    as Apple shows it, whatever its name fields or nickname say."""
    if contact.kind == "org" and contact.organization.company:
        return contact.organization.company
    n = contact.name
    full = " ".join(p for p in (n.prefix, n.first, n.middle, n.last, n.suffix) if p and p.strip())
    return full or contact.nickname or contact.organization.company or None


def _clean(text: str | None) -> str | None:
    if text is None:
        return None
    text = text.strip()
    return text or None


def _event_value(item: ItemInput) -> tuple[str, bool]:
    raw = (item.value or "").strip()
    omit_year = bool(item.omit_year)
    try:
        if raw.startswith("--"):
            raw, omit_year = raw[2:], True
        if omit_year and len(raw) == 10:  # a full date given with "no year": keep the month and day
            raw = raw[5:]
        if omit_year:
            date.fromisoformat(f"2000-{raw}")  # 2000 is a leap year, so Feb 29 is allowed
            return f"--{raw}", True
        date.fromisoformat(raw)
        return raw, False
    except ValueError as exc:
        raise EditError(f"Not a date: {item.value!r} (use YYYY-MM-DD, or MM-DD with omit_year)") from exc


def build_item(field: str, item: ItemInput, provenance: Provenance) -> Any:
    """An ItemInput as the list's model, validated and trimmed."""
    try:
        if field in ("emails", "phones", "urls"):
            value = _clean(item.value)
            if not value:
                raise EditError(f"{field}: a value is required")
            return LabeledValue(value=value, label=_clean(item.label), type=LIST_TYPES[field], is_primary=bool(item.is_primary), provenance=provenance)
        if field == "addresses":
            parts = {k: _clean(getattr(item, k)) for k in ("po_box", "extended", "street", "city", "region", "postal_code", "country", "country_code")}
            if not any(v for k, v in parts.items() if k != "country_code"):
                raise EditError("addresses: at least one part of the address is required")
            return Address(**parts, label=_clean(item.label), is_primary=bool(item.is_primary), provenance=provenance)
        if field == "events":
            kind = item.kind or "custom"
            if kind not in EVENT_KINDS:
                raise EditError(f"events: kind must be one of {', '.join(EVENT_KINDS)}")
            value, omit_year = _event_value(item)
            return Event(kind=kind, value=value, omit_year=omit_year, label=_clean(item.label), calendar=_clean(item.calendar), provenance=provenance)
        if field in ("notes", "relationships"):
            value = _clean(item.value)
            if not value:
                raise EditError(f"{field}: a value is required")
            return Note(value=value, provenance=provenance) if field == "notes" else Relationship(value=value, label=_clean(item.label), provenance=provenance)
        if field == "custom_fields":
            key, value = _clean(item.key), _clean(item.value)
            if not key or not value:
                raise EditError("custom_fields: a key and a value are required")
            return CustomField(key=key, value=value, provenance=provenance)
        if field == "past_organizations":
            parts = {k: _clean(getattr(item, k)) for k in ("company", "title", "department", "start", "end")}
            if not any(parts[k] for k in ("company", "title", "department")):
                raise EditError("past_organizations: a company, title or department is required")
            for k in ("start", "end"):
                if parts[k] and not _PARTIAL_DATE.match(parts[k]):
                    raise EditError(f"past_organizations: {k} must be YYYY, YYYY-MM or YYYY-MM-DD")
            return PastOrganization(**parts, provenance=provenance)
        if field in ("social_profiles", "im_handles"):
            value, username = _clean(item.value), _clean(item.username)
            if not (value or username):
                raise EditError(f"{field}: a value or username is required")
            return ServiceHandle(value=value or username or "", service=_clean(item.service), username=username, label=_clean(item.label), is_primary=bool(item.is_primary), provenance=provenance)
    except ValidationError as exc:
        raise EditError(f"{field}: {exc.errors()[0]['msg']}") from exc
    raise EditError(f"{field} can't be edited")


def _clean_tags(tags: list[str]) -> list[str]:
    cleaned: dict[str, str] = {}
    for tag in tags:
        tag = tag.strip()
        if not tag:
            continue
        if len(tag) > MAX_TAG:
            raise EditError(f"A tag is longer than {MAX_TAG} characters")
        cleaned.setdefault(tag.casefold(), tag)
    return list(cleaned.values())


def _suppress(contact: Contact, field: str, value: str, item_owners: list[Provenance | None], now: datetime) -> None:
    """Hold back a value from every source record that has it (editors' own values need no hold)."""
    for owner in item_owners:
        if owner is None or owner.source in EDIT_SOURCES:
            continue
        if not any((s.field, s.source, s.source_record_id, s.value) == (field, owner.source, owner.source_record_id, value) for s in contact.suppressed):
            contact.suppressed.append(Suppression(field=field, source=owner.source, source_record_id=owner.source_record_id, value=value, at=now))


def _scalar(path: str, value: Any) -> Any:
    if path not in EDITABLE_SCALARS:
        raise EditError(f"{path!r} can't be set (editable: {', '.join(EDITABLE_SCALARS)})")
    if path == "kind":
        if value not in ("individual", "org"):
            raise EditError("kind must be 'individual' or 'org'")
        return value
    if path == "deceased":
        if value is None:
            return False
        if not isinstance(value, bool):
            raise EditError("deceased must be true or false")
        return value
    if value is not None and not isinstance(value, str):
        raise EditError(f"{path} must be a string or null")
    if value is not None and len(value) > 1000:
        raise EditError(f"{path} is too long")
    if path == "gender":
        return normalize_gender(value)
    return _clean(value) or SCALAR_DEFAULTS.get(path)


def apply_patch(contact: Contact, patch: ContactPatch, editor: Editor, *, region: str = "US", now: datetime | None = None) -> Contact:
    """Apply a field-level edit to `contact` in place. Raises EditError or StaleItem."""
    now = now or datetime.now(UTC)
    before_derived = derived_display_name(contact)
    auto_name = not contact.display_name or contact.display_name == before_derived
    changed: set[str] = set()

    def set_scalar(path: str, value: Any) -> None:
        old = get_path(contact, path)
        if value == old:
            return
        owner = contact.field_provenance.get(path)
        if owner is not None and old not in (None, "", SCALAR_DEFAULTS.get(path)):
            _suppress(contact, path, _conflict_value(old), [owner], now)
        set_path(contact, path, value)
        contact.field_provenance[path] = editor.provenance(contact, path, now)
        changed.add(path)

    values = {path: _scalar(path, value) for path, value in patch.set.items()}
    for path, value in values.items():
        set_scalar(path, value)
    if "display_name" not in values and auto_name and changed & set(NAME_PATHS):
        derived = derived_display_name(contact)
        if derived and derived != contact.display_name:
            set_scalar("display_name", derived)

    by_field: dict[str, list[ListEdit]] = {}
    for edit in patch.lists:
        by_field.setdefault(edit.field, []).append(edit)
    for field, edits in by_field.items():
        setattr(contact, field, _edit_list(contact, field, edits, editor, region, now))
        changed.add(field)

    if patch.tags is not None:
        tags = _clean_tags(patch.tags)
        new = {t.casefold() for t in tags}
        removed = [t for t in contact.tags if t.casefold() not in new]
        for tag in removed:  # tags carry no owner: hold the tag back from every source record
            _suppress(contact, "tags", tag.casefold(), [Provenance(source=r.source, source_record_id=r.source_record_id, source_field="tags", imported_at=now) for r in contact.source_records], now)
        contact.suppressed = [s for s in contact.suppressed if not (s.field == "tags" and s.value in new)]
        if tags != contact.tags:
            contact.tags = tags
            changed.add("tags")

    for conflict in contact.conflicts:
        if conflict.status == "open" and conflict.field in changed:
            conflict.status, conflict.resolved_at, conflict.resolved_by, conflict.resolution_note = "resolved", now, editor.actor, "Edited in Weaver"
    contact.updated_at = now
    return contact


def _edit_list(contact: Contact, field: str, edits: list[ListEdit], editor: Editor, region: str, now: datetime) -> list[Any]:
    original = list(getattr(contact, field))
    replace: dict[int, Any] = {}
    removed: set[int] = set()
    added: list[Any] = []
    for edit in edits:
        if edit.op == "add":
            if edit.item is None:
                raise EditError(f"{field}: add needs an item")
            added.append(build_item(field, edit.item, editor.provenance(contact, field, now)))
            continue
        if edit.index is None or edit.current is None:
            raise EditError(f"{field}: {edit.op} needs the index and the current item")
        if edit.index in replace or edit.index in removed:
            raise EditError(f"{field}: item {edit.index} is edited twice")
        if edit.index >= len(original):
            raise StaleItem(f"{field} has no item {edit.index} any more; reload the contact")
        target = original[edit.index]
        seen = build_item(field, edit.current, editor.provenance(contact, field, now)) if _has_value(field, edit.current) else None
        if seen is None or value_key(field, seen, region) != value_key(field, target, region):
            raise StaleItem(f"{field} item {edit.index} is no longer the value you saw; reload the contact")
        if edit.op == "remove":
            removed.add(edit.index)
            continue
        if edit.item is None:
            raise EditError(f"{field}: update needs an item")
        replace[edit.index] = build_item(field, edit.item, editor.provenance(contact, field, now))

    result: list[Any] = []
    written: list[Any] = []  # items this edit adds or changes
    for index, item in enumerate(original):
        if index in removed:
            _suppress(contact, field, list_key(field, item, region), owners(item), now)
            continue
        new = replace.get(index)
        if new is None:
            result.append(item)
            continue
        written.append(new)
        if editor.owns(getattr(item, "provenance", None), contact) and not item.also_from:
            new.provenance = item.provenance  # already yours: keep the original stamp's identity
            new.provenance.imported_at = now
        else:
            _suppress(contact, field, list_key(field, item, region), owners(item), now)
        result.append(new)
    result += added
    written += added

    # A value may appear once. Only what this edit writes is checked: a card that repeats a value
    # itself keeps its repetition (it round-trips as written).
    for item in written:
        if sum(other is not item and list_key(field, other, region) == list_key(field, item, region) for other in result):
            raise EditError(f"{field}: {getattr(item, 'value', None) or 'that value'} is already on the contact")
    # A value you add back after removing it is yours again: stop holding the source's copy back.
    keys = {list_key(field, item, region) for item in written}
    contact.suppressed = [s for s in contact.suppressed if not (s.field == field and s.value in keys)]
    return result


def _has_value(field: str, item: ItemInput) -> bool:
    if field == "addresses":
        return any(getattr(item, k) for k in ("po_box", "extended", "street", "city", "region", "postal_code", "country"))
    if field == "past_organizations":
        return any(getattr(item, k) for k in ("company", "title", "department"))
    if field == "custom_fields":
        return bool((item.key or "").strip() and (item.value or "").strip())
    return bool((item.value or "").strip() or (field in ("social_profiles", "im_handles") and (item.username or "").strip()))


# ---------------------------------------------------------------------- create


def build_contact(draft: ContactDraft, editor: Editor = MANUAL, *, region: str = "US", now: datetime | None = None) -> Contact:
    now = now or datetime.now(UTC)
    contact = Contact(created_at=now, updated_at=now)
    patch = ContactPatch(
        set={path: get_path(draft, path) for path in EDITABLE_SCALARS if get_path(draft, path) not in (None, "", False)},
        lists=[ListEdit(field=field, op="add", item=item) for field in EDITABLE_LISTS for item in getattr(draft, field)],
        tags=draft.tags,
    )
    apply_patch(contact, patch, editor, region=region, now=now)
    if not contact.display_name:
        raise EditError("A new contact needs a name, a nickname or a company")
    return contact


# ---------------------------------------------------------------------- earlier versions


def forget_deletions(contact: Contact) -> None:
    """A restored contact goes back everywhere: forget the records that were deleted at a source, so
    the next sync creates them again. Their values stay."""
    gone = {(t.source, t.source_record_id) for t in contact.tombstones}
    contact.tombstones = []
    contact.source_records = [r for r in contact.source_records if (r.source, r.source_record_id) not in gone]
    contact.raw_fields = [f for f in contact.raw_fields if (f.source, f.source_record_id) not in gone]


def apply_version(contact: Contact, version: Contact, editor: Editor, *, region: str = "US", now: datetime | None = None) -> Contact:
    """Give `contact` the values of `version`, in place. Values it still has are left alone; those
    that come back are the editor's; those that go are held back from the sources that have them."""
    now = now or datetime.now(UTC)
    changed: set[str] = set()
    for path in SCALAR_FIELDS:
        old, new = get_path(contact, path), get_path(version, path)
        if old == new:
            continue
        owner = contact.field_provenance.get(path)
        if owner is not None and old not in (None, "", {}, SCALAR_DEFAULTS.get(path)):
            _suppress(contact, path, _conflict_value(old), [owner], now)
        set_path(contact, path, new)
        contact.field_provenance[path] = editor.provenance(contact, path, now)
        changed.add(path)

    for field in EDITABLE_LISTS:
        remaining = list(getattr(contact, field))
        bare = lambda item: item.model_dump(exclude={"provenance", "also_from"})  # noqa: E731
        result = []
        for wanted in getattr(version, field):
            same = next((i for i in remaining if bare(i) == bare(wanted)), None)
            if same is not None:
                remaining = [i for i in remaining if i is not same]
                result.append(same)
                continue
            result.append(wanted.model_copy(update={"provenance": editor.provenance(contact, field, now), "also_from": []}))
        for item in remaining:
            _suppress(contact, field, list_key(field, item, region), owners(item), now)
        if [bare(i) for i in result] != [bare(i) for i in getattr(contact, field)]:
            changed.add(field)
        setattr(contact, field, result)
        keys = {list_key(field, item, region) for item in result if editor.owns(item.provenance, contact)}
        contact.suppressed = [s for s in contact.suppressed if not (s.field == field and s.value in keys)]

    wanted_tags = {t.casefold() for t in version.tags}
    for tag in contact.tags:
        if tag.casefold() not in wanted_tags:
            _suppress(contact, "tags", tag.casefold(), [Provenance(source=r.source, source_record_id=r.source_record_id, source_field="tags", imported_at=now) for r in contact.source_records], now)
    contact.suppressed = [s for s in contact.suppressed if not (s.field == "tags" and s.value in wanted_tags)]
    if contact.tags != version.tags:
        contact.tags = list(version.tags)
        changed.add("tags")
    if [p.value or p.uri for p in contact.photos] != [p.value or p.uri for p in version.photos]:
        contact.photos = [p.model_copy(update={"provenance": editor.provenance(contact, "photos", now), "also_from": []}) for p in version.photos]

    for conflict in contact.conflicts:
        if conflict.status == "open" and conflict.field in changed:
            conflict.status, conflict.resolved_at, conflict.resolved_by, conflict.resolution_note = "resolved", now, editor.actor, "An earlier version was restored"
    contact.updated_at = now
    return contact


class ContactEditService:
    def __init__(self, store: ContactStore, reviews: ReviewQueueService) -> None:
        self.store = store
        self.reviews = reviews

    def create(self, draft: ContactDraft, editor: Editor = MANUAL) -> Contact:
        """A new contact. Like an import, one that shares an email or phone (or, failing that, the
        first and last name) with an existing contact opens a merge review instead of silently
        duplicating it."""
        contact = build_contact(draft, editor, region=self.store.default_region)
        matches = self.store.find_contacts_sharing_identifiers(identifiers_from_canonical(contact.model_dump(mode="json"), self.store.default_region))
        name_matches = [] if matches else same_name_elsewhere(self.store, contact, editor.source)
        if matches or name_matches:
            contact.link_state = "needs-review"
        contact = self.store.upsert(contact)
        if matches:
            shared = sorted({value for pairs in matches.values() for _, value in pairs})
            self.reviews.enqueue(
                review_type="merge",
                reason=f"Possible duplicate: {contact.display_name} (added by hand) shares {', '.join(shared)} with {len(matches)} existing contact(s)",
                related_contact_ids=[contact.contact_id, *matches],
                payload={"new_contact_id": contact.contact_id, "source": editor.source, "source_record_id": contact.contact_id, "candidates": [{"contact_id": cid, "shared": [{"kind": k, "value": v} for k, v in pairs]} for cid, pairs in matches.items()]},
            )
        elif name_matches:
            open_name_review(self.reviews, contact, name_matches, editor.source, contact.contact_id)
        return contact

    def edit(self, contact_id: str, patch: ContactPatch, editor: Editor, expected_seq: int) -> Contact:
        """Apply a field-level edit to the version the editor read. Raises LookupError (no such
        contact), NotEditable, StaleWrite (it changed since), EditError or StaleItem."""
        contact = self._editable(contact_id)
        if contact.sync_seq != expected_seq:
            raise StaleWrite(contact_id)
        was_open = {c.conflict_id for c in contact.conflicts if c.status == "open"}
        apply_patch(contact, patch, editor, region=self.store.default_region)
        saved = self.store.upsert(contact, expected_seq=expected_seq)
        self._close_conflict_reviews(saved, was_open, editor.actor, "Edited in Weaver")  # what the edit decided
        return saved

    def delete(self, contact_id: str, expected_seq: int | None = None) -> Contact:
        """Soft delete: hidden from lists and devices, restorable. The connections that are
        on delete their copies on the next sync; restoring creates them again."""
        contact = self._editable(contact_id)
        if expected_seq is not None and contact.sync_seq != expected_seq:
            raise StaleWrite(contact_id)
        contact.retention_state = "deleted"
        contact.updated_at = datetime.now(UTC)
        return self.store.upsert(contact, expected_seq=contact.sync_seq)

    def restore(self, contact_id: str, actor: str) -> Contact:
        """Bring back a deleted contact. Open downstream_delete reviews about it are closed: the
        delete they asked about is off. A later delete asks again."""
        contact = self.store.get(contact_id)
        if contact is None:
            raise LookupError(contact_id)
        if contact.retention_state != "deleted":
            raise NotEditable(f"Contact is {contact.retention_state}, not deleted")
        contact.retention_state = "active"
        contact.updated_at = datetime.now(UTC)
        forget_deletions(contact)
        saved = self.store.upsert(contact)
        self._close_delete_reviews(contact_id, actor)
        return saved

    def restore_version(self, contact_id: str, version_id: int, editor: Editor = MANUAL) -> Contact:
        """Put a contact back as it was at one point in its history, bringing it back if it was
        deleted. Like an edit by hand, so the next sync carries it to every connected source."""
        contact = self.store.get(contact_id)
        snapshot = self.store.get_version(contact_id, version_id)
        if contact is None or snapshot is None:
            raise LookupError(contact_id)
        if contact.retention_state == "merged":
            raise NotEditable(f"Contact is merged into {contact.merged_into}: undo the merge instead")
        version = Contact.model_validate(snapshot)
        was_open = [c.conflict_id for c in contact.conflicts if c.status == "open"]
        was_deleted = contact.retention_state == "deleted"
        apply_version(contact, version, editor, region=self.store.default_region)
        if was_deleted:
            contact.retention_state = "active"
            forget_deletions(contact)
        with changing(action="reverted"):
            saved = self.store.upsert(contact, expected_seq=contact.sync_seq)
        self._close_conflict_reviews(saved, was_open, editor.actor, "An earlier version was restored")
        if was_deleted:
            self._close_delete_reviews(contact_id, editor.actor)
        return saved

    def _close_conflict_reviews(self, saved: Contact, was_open: Iterable[str], actor: str, note: str) -> None:
        for conflict in saved.conflicts:
            if conflict.conflict_id in was_open and conflict.status == "resolved":
                for review in self.store.list_reviews("open", related_conflict_id=conflict.conflict_id):
                    self.reviews.resolve(review.review_id, "resolved", actor, chosen_action="resolved", resolution_note=note)

    def _close_delete_reviews(self, contact_id: str, actor: str) -> None:
        for review in self.store.list_reviews("open"):
            if review.review_type in ("downstream_delete", "tombstone") and contact_id in review.related_contact_ids:
                self.reviews.resolve(review.review_id, "ignored", actor, chosen_action=RESTORED, resolution_note="The contact was restored in Weaver")

    def _editable(self, contact_id: str) -> Contact:
        contact = self.store.get(contact_id)
        if contact is None:
            raise LookupError(contact_id)
        if contact.retention_state != "active":
            raise NotEditable(f"Contact is {contact.retention_state}" + (f" into {contact.merged_into}" if contact.merged_into else ""))
        return contact


def etag_of(contact: Contact) -> str:
    """The contact's version for If-Match: its change counter value."""
    return f'"{contact.sync_seq}"'


def parse_if_match(header: str | None) -> int | None:
    """The sync_seq an If-Match names, or None if it doesn't name one."""
    if not header:
        return None
    text = header.strip()
    if text.startswith("W/"):
        text = text[2:]
    try:
        return int(json.loads(text) if text.startswith('"') else text)
    except (ValueError, TypeError):
        return None
