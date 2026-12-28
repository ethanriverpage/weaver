"""A contact's history as people read it: who changed what, when, and from where.

Versions are whole snapshots (`app.core.history_store`). What a version changed is worked out here,
by comparing it with the one before.
"""

from __future__ import annotations

from collections.abc import Mapping
from datetime import datetime
from typing import Any, Literal

from pydantic import Field

from app.core.storage import ContactStore
from app.schemas.base import Schema
from app.schemas.contact import Contact
from app.services.editing import EDITABLE_LISTS
from app.services.ingest import SCALAR_DEFAULTS, SCALAR_FIELDS, get_path
from app.services.values import value_key

VersionAction = Literal["baseline", "created", "updated", "deleted", "restored", "reverted", "merged", "merged_into", "unmerged"]
VersionOrigin = Literal["you", "agent", "device", "sync", "system"]


class FieldChange(Schema):
    """One value that changed. No `before`: it was added; no `after`: it was removed."""

    field: str = Field(description="A scalar's path (`organization.title`) or a list (`emails`, `photos`, `tags`)")
    before: str | None = None
    after: str | None = None


class VersionInfo(Schema):
    version_id: int
    contact_id: str
    recorded_at: datetime
    action: VersionAction
    origin: VersionOrigin = Field(description="Who made the change: you in the console, an agent's token, a device, a sync, or Weaver itself")
    actor: str | None = Field(default=None, description="The username, or the label of the token or device")
    source: str | None = Field(default=None, description="The source the data came from, for syncs and imports")
    sync_run_id: str | None = None
    note: str | None = Field(default=None, description="For merges: the other contacts")


class ContactVersion(VersionInfo):
    changes: list[FieldChange] = Field(description="What this version changed from the one before it")
    current: bool = Field(description="The contact is this version now")


def _text(field: str, item: Any) -> str:
    if field == "addresses":
        value = ", ".join(p for p in (item.po_box, item.extended, item.street, item.city, item.region, item.postal_code, item.country) if p)
    elif field == "custom_fields":
        return f"{item.key}: {item.value}"
    elif field == "past_organizations":
        dates = f" ({item.start or '…'} to {item.end or '…'})" if item.start or item.end else ""
        return ", ".join(p for p in (item.title, item.department, item.company) if p) + dates
    elif field in ("social_profiles", "im_handles"):
        value = item.username or item.value
        return f"{item.service}: {value}" if item.service else value
    else:
        value = item.value
    label = getattr(item, "label", None) or (item.kind if field == "events" else None)
    return f"{value} ({label})" if label else value


def _scalar(value: Any) -> str | None:
    if value in (None, "", {}):
        return None
    return ("yes" if value else "no") if isinstance(value, bool) else str(value)


def _photo_key(snapshot: Mapping[str, Any]) -> list[str]:
    return [p["photo_hash"] for p in snapshot.get("photos") or []]


def compare(before: Mapping[str, Any], after: Mapping[str, Any]) -> list[FieldChange]:
    """What changed between two stored snapshots, in words."""
    old, new = (Contact.model_validate({**s, "photos": []}) for s in (before, after))
    changes: list[FieldChange] = []
    for path in SCALAR_FIELDS:
        a, b = get_path(old, path), get_path(new, path)
        if a != b:
            default = SCALAR_DEFAULTS.get(path)
            changes.append(FieldChange(field=path, before=None if a == default else _scalar(a), after=None if b == default else _scalar(b)))
    for field in EDITABLE_LISTS:
        gone, came = list(getattr(old, field)), []
        for item in getattr(new, field):
            match = next((g for g in gone if _text(field, g) == _text(field, item)), None)
            if match is None:
                came.append(item)
            else:
                gone.remove(match)
        for item in came:  # the same value under another label is one change, not two
            match = next((g for g in gone if value_key(field, g) == value_key(field, item)), None)
            if match is not None:
                gone.remove(match)
            changes.append(FieldChange(field=field, before=_text(field, match) if match is not None else None, after=_text(field, item)))
        changes += [FieldChange(field=field, before=_text(field, item)) for item in gone]
    changes += [FieldChange(field="tags", after=t) for t in new.tags if t not in old.tags]
    changes += [FieldChange(field="tags", before=t) for t in old.tags if t not in new.tags]
    had, has = _photo_key(before), _photo_key(after)
    if had != has:
        changes.append(FieldChange(field="photos", before="a photo" if had else None, after=("another photo" if had else "a photo") if has else None))
    return changes


class HistoryService:
    def __init__(self, store: ContactStore) -> None:
        self.store = store

    def versions(self, contact_id: str) -> list[ContactVersion]:
        """Newest first."""
        rows = self.store.list_versions(contact_id)
        result = []
        for index, row in enumerate(rows):
            first = row["action"] in ("baseline", "created") or index == 0
            changes = [] if first else compare(rows[index - 1]["snapshot_json"], row["snapshot_json"])
            result.append(ContactVersion(**{k: v for k, v in row.items() if k != "snapshot_json"}, changes=changes, current=index == len(rows) - 1))
        return result[::-1]

    def deletions(self) -> list[VersionInfo]:
        return [VersionInfo(**row) for row in self.store.last_deletions()]
