"""The webhook outbox: events are written in the same transaction as the change.

`emit` is called with the caller's connection, so an event exists exactly when its change was
committed: a rolled-back write leaves no delivery behind, and a crash after commit can't lose one.
The delivery worker (`app/services/webhooks.py`) sends what's pending.

A payload carries IDs and a short summary, never notes, journal text or contact details beyond a
name: receivers fetch the rest with an API token.
"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any
from uuid import uuid4

from sqlalchemy import Connection, select

from app.db.tables import webhook_deliveries_table, webhooks_table

EVENTS = (
    "contact.created",
    "contact.updated",
    "contact.deleted",
    "contact.merged",
    "interaction.logged",
    "journal.created",
    "reminder.due",
    "review.opened",
)
PING = "ping"


def subscribed(events: list[str], event: str) -> bool:
    return event == PING or "*" in events or event in events


def envelope(event: str, data: dict[str, Any], *, event_id: str | None = None, when: datetime | None = None) -> dict[str, Any]:
    return {"id": event_id or str(uuid4()), "event": event, "created_at": (when or datetime.now(UTC)).isoformat(), "data": data}


def emit(connection: Connection, event: str, data: dict[str, Any], *, dedupe_key: str | None = None, not_before: datetime | None = None, webhook_ids: list[str] | None = None) -> int:
    """Queue `event` for every enabled webhook subscribed to it. Returns how many were queued.

    `dedupe_key` makes it at most once per webhook (a repeat is skipped); `not_before` skips
    webhooks created after that time (a new webhook doesn't get older events)."""
    w = webhooks_table
    stmt = select(w.c.webhook_id, w.c.events_json, w.c.created_at).where(w.c.enabled.is_(True))
    if webhook_ids is not None:
        stmt = stmt.where(w.c.webhook_id.in_(webhook_ids))
    hooks = [row for row in connection.execute(stmt).all() if subscribed(row.events_json or [], event) and (not_before is None or row.created_at <= not_before)]
    if not hooks:
        return 0
    now = datetime.now(UTC)
    payload = envelope(event, data, when=now)
    d = webhook_deliveries_table
    if dedupe_key is not None:
        taken = set(connection.execute(select(d.c.webhook_id).where(d.c.dedupe_key == dedupe_key, d.c.webhook_id.in_([h.webhook_id for h in hooks]))).scalars())
        hooks = [h for h in hooks if h.webhook_id not in taken]
    for hook in hooks:
        connection.execute(d.insert().values(delivery_id=str(uuid4()), webhook_id=hook.webhook_id, event=event, event_id=payload["id"], payload_json=payload, status="pending", attempts=0, next_attempt_at=now, dedupe_key=dedupe_key, created_at=now))
    return len(hooks)


def contact_data(contact: Any) -> dict[str, Any]:
    return {"contact_id": contact.contact_id, "display_name": contact.display_name, "retention_state": contact.retention_state}
