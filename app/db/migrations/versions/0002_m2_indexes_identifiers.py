"""Lookup indexes and the contact_identifiers search table (with backfill).

- unique `contact_conflicts.conflict_id`, used to resolve a conflict without scanning every contact
- `contact_conflicts.status`, `review_queue_items.state` / `.related_conflict_id` indexes
- `(source, source_record_id)` index on source records, made unique in M3
- `contact_identifiers`: normalized emails (lowercase) and phones (E.164), backfilled from
  existing contacts

Revision ID: 0002_m2_indexes_identifiers
Revises: 0001_baseline
Create Date: 2026-12-18
"""

from __future__ import annotations

import json
import os

import sqlalchemy as sa
from alembic import op

from app.core.identifiers import identifiers_from_canonical

revision = "0002_m2_indexes_identifiers"
down_revision = "0001_baseline"
branch_labels = None
depends_on = None


def upgrade() -> None:
    with op.batch_alter_table("contact_conflicts") as batch:
        batch.create_unique_constraint("uq_contact_conflicts_conflict_id", ["conflict_id"])
        batch.create_index("ix_contact_conflicts_status", ["status"])
    op.create_index("ix_contact_source_records_source_key", "contact_source_records", ["source", "source_record_id"])
    op.create_index("ix_review_queue_items_state", "review_queue_items", ["state"])
    op.create_index("ix_review_queue_items_related_conflict_id", "review_queue_items", ["related_conflict_id"])

    identifiers = op.create_table(
        "contact_identifiers",
        sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
        sa.Column("contact_id", sa.String(), nullable=False),
        sa.Column("kind", sa.String(), nullable=False),
        sa.Column("value", sa.String(), nullable=False),
        sa.PrimaryKeyConstraint("id", name="pk_contact_identifiers"),
    )
    op.create_index("ix_contact_identifiers_contact_id", "contact_identifiers", ["contact_id"])
    op.create_index("ix_contact_identifiers_kind_value", "contact_identifiers", ["kind", "value"])

    region = os.getenv("WEAVER_DEFAULT_REGION", "US").upper()
    bind = op.get_bind()
    rows = bind.execute(sa.text("SELECT contact_id, canonical_json FROM contacts")).all()
    batch_rows = []
    for contact_id, payload in rows:
        if isinstance(payload, str):
            payload = json.loads(payload)
        for kind, value in identifiers_from_canonical(payload or {}, region):
            batch_rows.append({"contact_id": contact_id, "kind": kind, "value": value})
    if batch_rows:
        op.bulk_insert(identifiers, batch_rows)


def downgrade() -> None:
    op.drop_table("contact_identifiers")
    op.drop_index("ix_review_queue_items_related_conflict_id", table_name="review_queue_items")
    op.drop_index("ix_review_queue_items_state", table_name="review_queue_items")
    op.drop_index("ix_contact_source_records_source_key", table_name="contact_source_records")
    with op.batch_alter_table("contact_conflicts") as batch:
        batch.drop_index("ix_contact_conflicts_status")
        batch.drop_constraint("uq_contact_conflicts_conflict_id", type_="unique")
