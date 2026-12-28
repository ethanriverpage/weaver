"""Interactions and journal entries get their own tables.

- `interactions` + `interaction_contacts` (one interaction can be about several people) and
  `journal_entries` + `journal_contacts` (an entry can be about several people, or none).
- The interactions embedded in the contact JSON move to the tables with their ids. Every one was
  logged through the agent API, so `source` is "agent". A merged contact's interactions go to the
  contact it was merged into (merges already copied them there).
- `contacts.activity_text` (searchable text of interactions and journal entries) and
  `contacts.last_interaction_at`, both backfilled.
- `merge_events.links_json`: which interactions each contact had before the merge, so undoing a
  merge gives each contact its own again. Backfilled from the merge snapshots.

Downgrade puts the interactions back into the contact JSON (an `activity` becomes `other`, and an
interaction about several people is copied to each). Journal entries are dropped.

Revision ID: 0012_m19_interactions_journal
Revises: 0011_m18_ics_feeds
Create Date: 2026-12-21
"""

from __future__ import annotations

import json
from collections import defaultdict
from datetime import UTC, datetime

import sqlalchemy as sa
from alembic import op

from app.core.identifiers import activity_text
from app.db.tables import JsonType, UTCDateTime

revision = "0012_m19_interactions_journal"
down_revision = "0011_m18_ics_feeds"
branch_labels = None
depends_on = None

OLD_KINDS = {"call", "email", "meeting", "message", "other"}

contacts = sa.table(
    "contacts",
    sa.column("contact_id", sa.String),
    sa.column("canonical_json", JsonType()),
    sa.column("retention_state", sa.String),
    sa.column("merged_into", sa.String),
    sa.column("activity_text", sa.Text),
    sa.column("last_interaction_at", UTCDateTime()),
)
interactions = sa.table(
    "interactions",
    sa.column("interaction_id", sa.String),
    sa.column("kind", sa.String),
    sa.column("title", sa.String),
    sa.column("summary", sa.Text),
    sa.column("location", sa.String),
    sa.column("occurred_at", UTCDateTime()),
    sa.column("ends_at", UTCDateTime()),
    sa.column("logged_at", UTCDateTime()),
    sa.column("logged_by", sa.String),
    sa.column("source", sa.String),
    sa.column("external_id", sa.String),
)
links = sa.table("interaction_contacts", sa.column("interaction_id", sa.String), sa.column("contact_id", sa.String))
merge_events = sa.table("merge_events", sa.column("merge_event_id", sa.String), sa.column("snapshots_json", JsonType()), sa.column("links_json", JsonType()))


def _json(value):
    return json.loads(value) if isinstance(value, str) else (value or {})


def _when(value) -> datetime:
    parsed = datetime.fromisoformat(value) if isinstance(value, str) else value
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=UTC)


def upgrade() -> None:
    op.create_table(
        "interactions",
        sa.Column("interaction_id", sa.String(), nullable=False),
        sa.Column("kind", sa.String(), nullable=False),
        sa.Column("title", sa.String(), nullable=True),
        sa.Column("summary", sa.Text(), nullable=False, server_default=""),
        sa.Column("location", sa.String(), nullable=True),
        sa.Column("occurred_at", UTCDateTime(), nullable=False),
        sa.Column("ends_at", UTCDateTime(), nullable=True),
        sa.Column("logged_at", UTCDateTime(), nullable=False),
        sa.Column("logged_by", sa.String(), nullable=False),
        sa.Column("source", sa.String(), nullable=False),
        sa.Column("external_id", sa.String(), nullable=True),
        sa.PrimaryKeyConstraint("interaction_id", name="pk_interactions"),
    )
    op.create_index("ix_interactions_occurred_at", "interactions", ["occurred_at"])
    op.create_index("ix_interactions_source_external_id", "interactions", ["source", "external_id"], unique=True)
    op.create_table(
        "interaction_contacts",
        sa.Column("interaction_id", sa.String(), nullable=False),
        sa.Column("contact_id", sa.String(), nullable=False),
        sa.PrimaryKeyConstraint("interaction_id", "contact_id", name="pk_interaction_contacts"),
    )
    op.create_index("ix_interaction_contacts_contact_id", "interaction_contacts", ["contact_id"])
    op.create_table(
        "journal_entries",
        sa.Column("entry_id", sa.String(), nullable=False),
        sa.Column("body", sa.Text(), nullable=False),
        sa.Column("occurred_at", UTCDateTime(), nullable=False),
        sa.Column("created_at", UTCDateTime(), nullable=False),
        sa.Column("updated_at", UTCDateTime(), nullable=False),
        sa.Column("author", sa.String(), nullable=False),
        sa.PrimaryKeyConstraint("entry_id", name="pk_journal_entries"),
    )
    op.create_index("ix_journal_entries_occurred_at", "journal_entries", ["occurred_at"])
    op.create_table(
        "journal_contacts",
        sa.Column("entry_id", sa.String(), nullable=False),
        sa.Column("contact_id", sa.String(), nullable=False),
        sa.PrimaryKeyConstraint("entry_id", "contact_id", name="pk_journal_contacts"),
    )
    op.create_index("ix_journal_contacts_contact_id", "journal_contacts", ["contact_id"])
    with op.batch_alter_table("contacts") as batch:
        batch.add_column(sa.Column("activity_text", sa.Text(), nullable=False, server_default=""))
        batch.add_column(sa.Column("last_interaction_at", UTCDateTime(), nullable=True))
        batch.create_index("ix_contacts_last_interaction_at", ["last_interaction_at"])
    with op.batch_alter_table("merge_events") as batch:
        batch.add_column(sa.Column("links_json", JsonType(), nullable=True))

    bind = op.get_bind()
    rows = bind.execute(sa.select(contacts.c.contact_id, contacts.c.canonical_json, contacts.c.retention_state, contacts.c.merged_into)).all()
    merged_into = {row.contact_id: row.merged_into for row in rows if row.retention_state == "merged" and row.merged_into}

    def target(contact_id: str) -> str:
        seen = set()
        while contact_id in merged_into and contact_id not in seen:
            seen.add(contact_id)
            contact_id = merged_into[contact_id]
        return contact_id

    moved: dict[str, dict] = {}
    linked: set[tuple[str, str]] = set()
    for row in rows:
        payload = _json(row.canonical_json)
        embedded = payload.pop("interactions", None)
        if embedded is None:
            continue
        for item in embedded:
            iid = item["interaction_id"]
            moved.setdefault(iid, item)
            linked.add((iid, target(row.contact_id)))
        bind.execute(sa.update(contacts).where(contacts.c.contact_id == row.contact_id).values(canonical_json=payload))

    if moved:
        bind.execute(
            sa.insert(interactions),
            [
                {
                    "interaction_id": iid,
                    "kind": item.get("kind") or "other",
                    "title": None,
                    "summary": item.get("summary") or "",
                    "location": None,
                    "occurred_at": _when(item["occurred_at"]),
                    "ends_at": None,
                    "logged_at": _when(item.get("logged_at") or item["occurred_at"]),
                    "logged_by": item.get("logged_by") or "agent",
                    "source": "agent",
                    "external_id": None,
                }
                for iid, item in moved.items()
            ],
        )
    if linked:
        bind.execute(sa.insert(links), [{"interaction_id": iid, "contact_id": cid} for iid, cid in sorted(linked)])

    by_contact: dict[str, list[dict]] = defaultdict(list)
    for iid, cid in linked:
        by_contact[cid].append(moved[iid])
    for cid, items in by_contact.items():
        bind.execute(
            sa.update(contacts)
            .where(contacts.c.contact_id == cid)
            .values(activity_text=activity_text(i.get("summary") for i in items), last_interaction_at=max(_when(i["occurred_at"]) for i in items))
        )

    for event in bind.execute(sa.select(merge_events.c.merge_event_id, merge_events.c.snapshots_json)).all():
        snapshots = event.snapshots_json if not isinstance(event.snapshots_json, str) else json.loads(event.snapshots_json)
        event_links = {snap["contact_id"]: {"interactions": [i["interaction_id"] for i in snap.get("interactions") or []], "journal": []} for snap in snapshots or [] if snap.get("contact_id")}
        bind.execute(sa.update(merge_events).where(merge_events.c.merge_event_id == event.merge_event_id).values(links_json=event_links))


def downgrade() -> None:
    bind = op.get_bind()
    items = {row.interaction_id: row for row in bind.execute(sa.select(interactions)).all()}
    embedded: dict[str, list[dict]] = defaultdict(list)
    for iid, cid in bind.execute(sa.select(links.c.interaction_id, links.c.contact_id)).all():
        row = items.get(iid)
        if row is None:
            continue
        summary = row.summary or row.title or ""
        if row.title and row.summary:
            summary = f"{row.title}: {row.summary}"
        embedded[cid].append({"interaction_id": iid, "kind": row.kind if row.kind in OLD_KINDS else "other", "summary": summary, "occurred_at": _when(row.occurred_at).isoformat(), "logged_at": _when(row.logged_at).isoformat(), "logged_by": row.logged_by})
    for cid, contact_items in embedded.items():
        payload = bind.execute(sa.select(contacts.c.canonical_json).where(contacts.c.contact_id == cid)).scalar_one_or_none()
        if payload is None:
            continue
        payload = _json(payload)
        payload["interactions"] = sorted(contact_items, key=lambda i: i["occurred_at"])
        bind.execute(sa.update(contacts).where(contacts.c.contact_id == cid).values(canonical_json=payload))

    with op.batch_alter_table("merge_events") as batch:
        batch.drop_column("links_json")
    with op.batch_alter_table("contacts") as batch:
        batch.drop_index("ix_contacts_last_interaction_at")
        batch.drop_column("last_interaction_at")
        batch.drop_column("activity_text")
    op.drop_index("ix_journal_contacts_contact_id", table_name="journal_contacts")
    op.drop_table("journal_contacts")
    op.drop_index("ix_journal_entries_occurred_at", table_name="journal_entries")
    op.drop_table("journal_entries")
    op.drop_index("ix_interaction_contacts_contact_id", table_name="interaction_contacts")
    op.drop_table("interaction_contacts")
    op.drop_index("ix_interactions_source_external_id", table_name="interactions")
    op.drop_index("ix_interactions_occurred_at", table_name="interactions")
    op.drop_table("interactions")
