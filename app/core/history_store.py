"""Contact versions: one row per change to a contact, written in the same transaction as the change.

A version is the whole contact as it was after the change, so any of them can be put back. What a
version leaves out is bookkeeping: source records and raw lines (kept as revisions of the source's
own payloads), conflicts and tombstones. Photos are stored once each, by hash.

A write that changes nothing you could see (a new version stamp from a sync, say) records nothing.
Contacts from before history existed get a `baseline` version, as they were, at their first change.
"""

from __future__ import annotations

import hashlib
import json
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import Connection, insert, select

from app.core.change_context import current_change
from app.db.tables import contact_version_photos_table, contact_versions_table, media_table
from app.schemas.contact import Contact

# Never in a version: kept elsewhere, or meaningless once restored.
_LEFT_OUT = ("source_records", "raw_fields", "conflicts", "tombstones", "sync_seq", "last_interaction_at", "keep_in_touch_days", "archived_at")
# In a version, but a difference only in these isn't a change to the contact.
_UNSEEN = {"provenance", "also_from", "field_provenance", "suppressed", "updated_at", "created_at", "link_state", "params", "artifacts"}


def _photo_ref(connection: Connection, photo: dict[str, Any], *, store: bool) -> dict[str, Any]:
    """A photo without its image, which is stored once under its hash."""
    digest = hashlib.sha256((photo.get("value") or photo.get("uri") or "").encode()).hexdigest()
    if store:
        t = contact_version_photos_table
        if connection.execute(select(t.c.photo_hash).where(t.c.photo_hash == digest)).first() is None:
            connection.execute(insert(t).values(photo_hash=digest, payload_json={"value": photo.get("value") or "", "artifacts": photo.get("artifacts") or []}))
    return {**{k: v for k, v in photo.items() if k not in ("value", "artifacts")}, "photo_hash": digest}


def _snapshot(connection: Connection, payload: dict[str, Any], photos: list[dict[str, Any]], *, store: bool) -> dict[str, Any]:
    return {**{k: v for k, v in payload.items() if k not in _LEFT_OUT}, "photos": [_photo_ref(connection, p, store=store) for p in photos]}


def visible(value: Any) -> Any:
    """A snapshot without what nobody sees: two snapshots with the same visible part are the same."""
    if isinstance(value, dict):
        return {k: visible(v) for k, v in value.items() if k not in _UNSEEN and v not in (None, [], {}, "")}
    if isinstance(value, list):
        return [visible(v) for v in value]
    return value


def stored_photos(connection: Connection, contact_id: str) -> list[dict[str, Any]]:
    t = media_table
    return [row.payload_json for row in connection.execute(select(t.c.payload_json).where(t.c.contact_id == contact_id, t.c.media_kind == "photo").order_by(t.c.id))]


def record_version(connection: Connection, contact_id: str, before: tuple[dict[str, Any], list[dict[str, Any]]] | None, after: dict[str, Any], photos: list[dict[str, Any]], *, action: str | None = None, actor: str | None = None, note: str | None = None) -> None:
    """Record a contact's new state. `before` is the payload and photos it had, None if it's new."""
    if before is not None:  # read it as today's model would: a field added since isn't a change
        stored = json.loads(before[0]) if isinstance(before[0], str) else before[0]
        before = (Contact.model_validate(stored).model_dump(mode="json"), before[1])
    t = contact_versions_table
    old = _snapshot(connection, before[0], before[1], store=False) if before else None
    new = _snapshot(connection, after, photos, store=False)
    if old is not None and visible(old) == visible(new):
        return
    now = datetime.now(UTC)
    if old is not None and connection.execute(select(t.c.version_id).where(t.c.contact_id == contact_id).limit(1)).first() is None:
        was = before[0].get("updated_at")
        connection.execute(insert(t).values(contact_id=contact_id, recorded_at=datetime.fromisoformat(was) if was else now, action="baseline", origin="system", snapshot_json=_snapshot(connection, *before, store=True)))
    change = current_change()
    was_state, state = (old or {}).get("retention_state"), new.get("retention_state")
    if action is None:
        if old is None:
            action = "created"
        elif state == "deleted" and was_state != "deleted":
            action = "deleted"
        elif change.action:
            action = change.action
        elif was_state == "deleted" and state == "active":
            action = "restored"
        else:
            action = "updated"
    connection.execute(insert(t).values(contact_id=contact_id, recorded_at=now, action=action, origin=change.origin, actor=actor or change.actor, source=change.source, sync_run_id=change.sync_run_id, note=note or change.note, snapshot_json=_snapshot(connection, after, photos, store=True)))


def with_images(connection: Connection, snapshot: dict[str, Any]) -> dict[str, Any]:
    """A stored snapshot with its photos' images put back."""
    hashes = [p["photo_hash"] for p in snapshot.get("photos", [])]
    if not hashes:
        return snapshot
    t = contact_version_photos_table
    images = {row.photo_hash: row.payload_json for row in connection.execute(select(t.c.photo_hash, t.c.payload_json).where(t.c.photo_hash.in_(hashes)))}
    photos = [{**{k: v for k, v in p.items() if k != "photo_hash"}, **images[p["photo_hash"]]} for p in snapshot["photos"]]
    return {**snapshot, "photos": photos}
