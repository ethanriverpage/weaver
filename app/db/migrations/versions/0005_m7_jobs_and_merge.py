"""Job leases and retries, soft merge with merge events, contact retention state.

- `sync_jobs` gains a lease (`lease_expires_at`, `locked_by`) and retry counters. A job left
  locked by the old code (no lease) is unlocked, since nothing can still be running it.
- `contacts.retention_state` / `merged_into` replace hard-deleting merged contacts.
- `merge_events` keeps a snapshot of every merge so it can be undone.
- `contact_conflicts.value_sources_json` records where each conflicting value came from.

Revision ID: 0005_m7_jobs_and_merge
Revises: 0004_m3_source_identity
Create Date: 2026-12-18
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

from app.db.tables import JsonType, UTCDateTime

revision = "0005_m7_jobs_and_merge"
down_revision = "0004_m3_source_identity"
branch_labels = None
depends_on = None


def upgrade() -> None:
    with op.batch_alter_table("sync_jobs") as batch:
        batch.add_column(sa.Column("lease_expires_at", UTCDateTime()))
        batch.add_column(sa.Column("locked_by", sa.String()))
        batch.add_column(sa.Column("attempts", sa.Integer(), nullable=False, server_default="0"))
        batch.add_column(sa.Column("max_attempts", sa.Integer(), nullable=False, server_default="5"))
    op.execute("UPDATE sync_jobs SET locked_at = NULL")

    with op.batch_alter_table("contacts") as batch:
        batch.add_column(sa.Column("retention_state", sa.String(), nullable=False, server_default="active"))
        batch.add_column(sa.Column("merged_into", sa.String()))
    op.create_index("ix_contacts_retention_state", "contacts", ["retention_state"])
    op.create_index("ix_contacts_merged_into", "contacts", ["merged_into"])

    with op.batch_alter_table("contact_conflicts") as batch:
        batch.add_column(sa.Column("value_sources_json", JsonType()))

    op.create_table(
        "merge_events",
        sa.Column("merge_event_id", sa.String(), nullable=False),
        sa.Column("winner_id", sa.String(), nullable=False),
        sa.Column("loser_ids_json", JsonType(), nullable=False),
        sa.Column("snapshots_json", JsonType(), nullable=False),
        sa.Column("merged_at", UTCDateTime(), nullable=False),
        sa.Column("actor", sa.String()),
        sa.Column("review_id", sa.String()),
        sa.Column("unmerged_at", UTCDateTime()),
        sa.Column("unmerged_by", sa.String()),
        sa.PrimaryKeyConstraint("merge_event_id", name="pk_merge_events"),
    )
    op.create_index("ix_merge_events_winner_id", "merge_events", ["winner_id"])


def downgrade() -> None:
    op.drop_index("ix_merge_events_winner_id", table_name="merge_events")
    op.drop_table("merge_events")
    with op.batch_alter_table("contact_conflicts") as batch:
        batch.drop_column("value_sources_json")
    op.drop_index("ix_contacts_merged_into", table_name="contacts")
    op.drop_index("ix_contacts_retention_state", table_name="contacts")
    with op.batch_alter_table("contacts") as batch:
        batch.drop_column("merged_into")
        batch.drop_column("retention_state")
    with op.batch_alter_table("sync_jobs") as batch:
        batch.drop_column("max_attempts")
        batch.drop_column("attempts")
        batch.drop_column("locked_by")
        batch.drop_column("lease_expires_at")
